"""Socket Unix signer (`signer/signer.sock`, izin 600): satu permintaan per koneksi.

Path yang sudah ada hanya dihapus bila itu socket milik user ini dan tidak ada yang
mendengarkan (sisa signer yang mati); berkas lain, socket milik user lain, atau signer yang masih
hidup membuat start gagal.
"""

import contextlib
import logging
import os
import socket
import stat
import threading
from collections.abc import Callable
from pathlib import Path

from taos.signer.protocol import MAX_REQUEST_BYTES, encode

_log = logging.getLogger("taos.signer")
MAX_CONNECTIONS = 4
# sun_path: 104 byte di macOS, 108 di Linux (termasuk NUL).
MAX_SOCKET_PATH = 100

LineHandler = Callable[[bytes], dict[str, str]]


class SignerStartupError(RuntimeError):
    """Signer menolak start (izin, path socket, atau signer lain masih hidup)."""


def prepare_socket_path(path: Path) -> None:
    if len(str(path).encode()) > MAX_SOCKET_PATH:
        raise SignerStartupError(f"socket path too long for AF_UNIX: {path}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode):
        raise SignerStartupError(f"{path} exists and is not a socket; refusing to replace it")
    if info.st_uid != os.geteuid():
        raise SignerStartupError(f"{path} is owned by another user; refusing to replace it")
    if _is_listening(path):
        raise SignerStartupError(f"another signer is already listening on {path}")
    path.unlink()


def _is_listening(path: Path) -> bool:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
        except OSError:
            return False
    return True


class SignerServer:
    def __init__(self, path: Path, handler: LineHandler, *, timeout_s: float) -> None:
        self._path = path
        self._handler = handler
        self._timeout_s = timeout_s
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def start(self) -> None:
        prepare_socket_path(self._path)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(self._path))
            # chmod, bukan umask (umask berlaku untuk seluruh proses); folder signer sudah 700.
            os.chmod(self._path, 0o600)
            sock.listen(MAX_CONNECTIONS)
        except OSError:
            sock.close()
            raise
        sock.settimeout(0.5)
        self._sock = sock
        self._thread = threading.Thread(target=self._accept_loop, name="taos-signer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None
        if self._sock is not None:
            self._sock.close()
            self._sock = None
        with contextlib.suppress(FileNotFoundError):
            self._path.unlink()

    def _accept_loop(self) -> None:
        assert self._sock is not None  # noqa: S101
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                if not self._stop.is_set():
                    _log.exception("signer accept failed")
                return
            if not self._slots.acquire(blocking=False):
                _send(conn, {"rejected": "signer busy; try again"})
                conn.close()
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(self._timeout_s)
            # Baca paling banyak batas + 1 byte: kelebihannya cukup untuk menolak "too large"
            # tanpa pernah menampung permintaan yang lebih besar di memori.
            line = conn.makefile("rb").readline(MAX_REQUEST_BYTES + 1)
            if line:
                _send(conn, self._handler(line))
        except OSError:
            _log.warning("signer client went away or timed out")
        finally:
            conn.close()
            self._slots.release()


def _send(conn: socket.socket, reply: dict[str, str]) -> None:
    with contextlib.suppress(OSError):
        conn.sendall(encode(reply))
