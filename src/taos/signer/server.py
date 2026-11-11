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
import time
from collections.abc import Callable
from pathlib import Path

from taos.signer import peercred
from taos.signer.protocol import MAX_REQUEST_BYTES, encode
from taos.unixsock import drain_and_close, listen_unix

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
    """`allowed_uids`: uid peer yang dilayani (dicek sebelum permintaan dibaca).

    `group_access`: socket 660 untuk mode user khusus (agent di grup yang sama); default 600.
    """

    def __init__(  # noqa: PLR0913 - konfigurasi server, semuanya keyword
        self,
        path: Path,
        handler: LineHandler,
        *,
        timeout_s: float,
        allowed_uids: frozenset[int],
        allow_unverified: bool = False,
        group_access: bool = False,
    ) -> None:
        self._path = path
        self._handler = handler
        self._timeout_s = timeout_s
        self._allowed_uids = allowed_uids
        self._allow_unverified = allow_unverified
        self._mode = 0o660 if group_access else 0o600
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def start(self) -> None:
        prepare_socket_path(self._path)
        # umask ketat selama bind agar socket tidak pernah ada dengan izin longgar (L2);
        # signer belum menjalankan thread lain saat start, jadi perubahan proses ini aman.
        previous = os.umask(0o077)
        try:
            sock = listen_unix(self._path, mode=self._mode, backlog=MAX_CONNECTIONS)
        except FileExistsError:
            # Signer lain mempublikasikan socket-nya di antara pemeriksaan dan link.
            msg = f"another signer is already listening on {self._path}"
            raise SignerStartupError(msg) from None
        finally:
            os.umask(previous)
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
            refusal = self._refuse_peer(conn)
            if refusal is not None:
                _log.warning("signer refused a client: %s", refusal)
                _send(conn, {"rejected": refusal})
                return
            line = _read_line(conn, time.monotonic() + self._timeout_s)
            if line:
                _send(conn, self._handler(line))
            if line and not line.endswith(b"\n"):  # tidak terbaca utuh (mis. kebesaran)
                drain_and_close(conn)
        except (OSError, _DeadlineError):
            _log.warning("signer client went away or exceeded the request deadline")
        finally:
            conn.close()
            self._slots.release()

    def _refuse_peer(self, conn: socket.socket) -> str | None:
        uid = peercred.peer_uid(conn)
        if uid is None:
            return None if self._allow_unverified else "peer credentials unavailable"
        return None if uid in self._allowed_uids else "peer is not allowed"


class _DeadlineError(Exception):
    pass


def _read_line(conn: socket.socket, deadline: float) -> bytes:
    """Satu baris dengan tenggat TOTAL per koneksi (M3), bukan per recv.

    Membaca paling banyak batas + 1 byte: kelebihannya cukup untuk menolak "too large" tanpa
    menampung permintaan yang lebih besar.
    """
    buffer = bytearray()
    while len(buffer) <= MAX_REQUEST_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _DeadlineError
        conn.settimeout(remaining)
        try:
            chunk = conn.recv(MAX_REQUEST_BYTES + 1 - len(buffer))
        except TimeoutError:
            raise _DeadlineError from None
        if not chunk:
            break
        buffer += chunk
        newline = buffer.find(b"\n")
        if newline >= 0:
            return bytes(buffer[: newline + 1])
    return bytes(buffer)


def _send(conn: socket.socket, reply: dict[str, str]) -> None:
    with contextlib.suppress(OSError):
        conn.sendall(encode(reply))
