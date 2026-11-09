"""Server RPC di daemon: socket Unix `rpc.sock` di folder profil, izin 600.

Satu thread menerima koneksi; tiap koneksi dilayani thread sendiri dengan batas waktu, dan jumlah
koneksi serentak dibatasi. Socket lama dari proses yang mati dihapus saat start: pemanggil sudah
memegang `run.lock`, jadi tidak ada daemon lain yang memilikinya.
"""

import contextlib
import logging
import os
import socket
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from taos.config.profile import ProfilePaths
from taos.rpc.protocol import MAX_LINE, ProtocolError, decode_request, encode

_log = logging.getLogger("taos.rpc")
SOCKET_FILE = "rpc.sock"
# sun_path: 104 byte di macOS, 108 di Linux (termasuk NUL).
MAX_SOCKET_PATH = 100
CONNECTION_TIMEOUT_S = 5
MAX_CONNECTIONS = 8
# Handler panic menutup posisi di venue: tunggu sampai selesai sebelum runtime ditutup. Satu
# tenggat total, di bawah TimeoutStopSec systemd (60 s) agar shutdown tidak di-SIGKILL.
DRAIN_TIMEOUT_S = 20

Handler = Callable[[dict[str, object]], object]


class RpcUnavailableError(RuntimeError):
    """RPC tidak bisa dibuka (mis. path socket terlalu panjang); daemon tetap jalan tanpanya."""


def socket_path(paths: ProfilePaths) -> Path:
    return paths.root / SOCKET_FILE


class RpcServer:
    def __init__(self, path: Path, handlers: Mapping[str, Handler]) -> None:
        self._path = path
        self._handlers = dict(handlers)
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._workers: set[threading.Thread] = set()
        self._workers_lock = threading.Lock()

    def start(self) -> None:
        if len(str(self._path).encode()) > MAX_SOCKET_PATH:
            raise RpcUnavailableError(f"socket path too long for AF_UNIX: {self._path}")
        with contextlib.suppress(FileNotFoundError):
            self._path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(self._path))
            # chmod, bukan umask (umask berlaku untuk seluruh proses dan thread lain). Sebelum
            # chmod, user lain tetap tidak bisa connect: folder profil 700 dan socket tanpa w.
            os.chmod(self._path, 0o600)
            sock.listen(MAX_CONNECTIONS)
        except OSError:
            sock.close()
            raise
        sock.settimeout(0.5)  # agar loop accept memeriksa permintaan berhenti
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, name="taos-rpc", daemon=True)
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
        with self._workers_lock:
            workers = list(self._workers)
        deadline = time.monotonic() + DRAIN_TIMEOUT_S
        for worker in workers:  # handler yang sedang berjalan (mis. panic) diselesaikan dulu
            worker.join(max(0.0, deadline - time.monotonic()))
            if worker.is_alive():
                _log.error("rpc handler still running after %ss at shutdown", DRAIN_TIMEOUT_S)

    def _accept_loop(self) -> None:
        assert self._sock is not None  # noqa: S101
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                if not self._stop.is_set():
                    _log.exception("rpc accept failed")
                return
            if not self._slots.acquire(blocking=False):
                self._reply(conn, {"ok": False, "error": "daemon busy; try again"})
                conn.close()
                continue
            worker = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            with self._workers_lock:
                self._workers.add(worker)
            worker.start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(CONNECTION_TIMEOUT_S)
            line = conn.makefile("rb").readline(MAX_LINE + 1)
            self._reply(conn, self._dispatch(line))
        except OSError:
            _log.warning("rpc client went away")
        finally:
            conn.close()
            self._slots.release()
            with self._workers_lock:
                self._workers.discard(threading.current_thread())

    def _dispatch(self, line: bytes) -> dict[str, object]:
        try:
            if len(line) > MAX_LINE:
                raise ProtocolError("request too large")
            method, params = decode_request(line)
            handler = self._handlers.get(method)
            if handler is None:
                raise ProtocolError(f"unknown method {method!r}")
            return {"ok": True, "result": handler(params)}
        except (ProtocolError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            _log.exception("rpc handler failed")
            return {"ok": False, "error": "internal error; see the daemon log"}

    @staticmethod
    def _reply(conn: socket.socket, message: dict[str, object]) -> None:
        with contextlib.suppress(OSError):
            conn.sendall(encode(message))
