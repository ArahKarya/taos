"""Server RPC di daemon: socket Unix `rpc.sock` di folder profil, izin 600.

Satu thread menerima koneksi; tiap koneksi dilayani thread sendiri dengan batas waktu, dan jumlah
koneksi serentak dibatasi. Socket lama dari proses yang mati dihapus saat start: pemanggil sudah
memegang `run.lock`, jadi tidak ada daemon lain yang memilikinya.

`allowed_uids` (hanya `rpc-ui.sock`, review U3 L1): uid peer dari kernel (`peercred`) harus ada di
himpunan itu; selain itu koneksi ditutup tanpa dibaca dan dicatat sekali per uid per menit. Di
platform tanpa mekanisme peercred hanya izin berkas yang berlaku (fallback dev). `rpc.sock`
tidak memakai pemeriksaan ini (izin 600 = hanya user daemon).
"""

import contextlib
import logging
import socket
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from taos.config.profile import ProfilePaths
from taos.rpc.peercred import PeerCredError, peer_uid
from taos.rpc.protocol import MAX_LINE, ProtocolError, decode_request, encode
from taos.unixsock import SocketPathTooLongError, check_path_length, drain_and_close, listen_unix

_log = logging.getLogger("taos.rpc")
SOCKET_FILE = "rpc.sock"
# U3 (B60): socket kedua untuk dashboard (user unix lain, grup `taos-ui`), registry handler sendiri
# dan slot koneksi sendiri: lalu lintas web tidak pernah memakai slot `rpc.sock`.
UI_SOCKET_FILE = "rpc-ui.sock"
UI_MAX_CONNECTIONS = 4
CONNECTION_TIMEOUT_S = 5
MAX_CONNECTIONS = 8
# Handler panic menutup posisi di venue: tunggu sampai selesai sebelum runtime ditutup. Satu
# tenggat total, di bawah TimeoutStopSec systemd (60 s) agar shutdown tidak di-SIGKILL.
DRAIN_TIMEOUT_S = 20
REFUSAL_LOG_INTERVAL_S = 60.0
# B58: metode baca dashboard (cache candle, salinan quote) paling banyak sekian sekaligus, agar
# `status`/`kill`/`panic` selalu punya slot walau bacaan UI tersendat.
READ_METHODS = frozenset({"market", "candles", "activity"})
MAX_READ_HANDLERS = 2
# `regime` menunggu bursa sampai beberapa detik: satu slot sendiri, tidak mengurangi slot bacaan
# hidup (market/candles/activity) milik Monitor Live.
SLOW_READ_METHODS = frozenset({"regime"})
MAX_SLOW_HANDLERS = 1

Handler = Callable[[dict[str, object]], object]


class RpcUnavailableError(RuntimeError):
    """RPC tidak bisa dibuka (mis. path socket terlalu panjang); daemon tetap jalan tanpanya."""


def socket_path(paths: ProfilePaths) -> Path:
    return paths.root / SOCKET_FILE


def ui_socket_path(paths: ProfilePaths) -> Path:
    return paths.root / UI_SOCKET_FILE


class RpcServer:
    def __init__(  # noqa: PLR0913 - opsi socket keyword-only
        self,
        path: Path,
        handlers: Mapping[str, Handler],
        *,
        mode: int = 0o600,
        max_connections: int | None = None,
        allowed_uids: frozenset[int] | None = None,
        uid_of: Callable[[socket.socket], int | None] = peer_uid,
    ) -> None:
        self._path = path
        self._handlers = dict(handlers)
        self._mode = mode
        self._max_connections = MAX_CONNECTIONS if max_connections is None else max_connections
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(self._max_connections)
        self._read_slots = threading.BoundedSemaphore(MAX_READ_HANDLERS)
        self._slow_slots = threading.BoundedSemaphore(MAX_SLOW_HANDLERS)
        self._workers: set[threading.Thread] = set()
        self._workers_lock = threading.Lock()
        self._allowed_uids = allowed_uids
        self._uid_of = uid_of
        self._refusals: dict[int | None, float] = {}

    def start(self) -> None:
        try:
            check_path_length(self._path)
        except SocketPathTooLongError as exc:
            raise RpcUnavailableError(str(exc)) from None
        with contextlib.suppress(FileNotFoundError):
            self._path.unlink()
        # listen_unix: bind di bawah umask 077 (hanya selama bind; thread lain paling-paling dapat
        # izin lebih ketat), chmod `mode` (600; socket UI 660 bila profil dibagi), listen, lalu
        # link. Path akhir tidak pernah setengah jadi.
        sock = listen_unix(self._path, mode=self._mode, backlog=self._max_connections)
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
            if not self._peer_allowed(conn):
                conn.close()
                continue
            if not self._slots.acquire(blocking=False):
                self._reply(conn, {"ok": False, "error": "daemon busy; try again"})
                conn.close()
                continue
            worker = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            with self._workers_lock:
                self._workers.add(worker)
            worker.start()

    def _peer_allowed(self, conn: socket.socket) -> bool:
        if self._allowed_uids is None:
            return True
        try:
            uid = self._uid_of(conn)
        except PeerCredError:
            uid = -1  # kernel tidak menjawab: tolak (fail closed)
        if uid is None:
            return True  # platform tanpa peercred: izin berkas saja (fallback dev)
        if uid in self._allowed_uids:
            return True
        now = time.monotonic()
        last = self._refusals.get(uid)
        if last is None or now - last >= REFUSAL_LOG_INTERVAL_S:
            self._refusals = {**self._refusals, uid: now}
            _log.warning("rpc-ui refused a connection from uid %s", uid)
        return False

    def _serve(self, conn: socket.socket) -> None:
        deadline = time.monotonic() + CONNECTION_TIMEOUT_S  # drain tidak memperpanjang koneksi
        try:
            conn.settimeout(CONNECTION_TIMEOUT_S)
            line = conn.makefile("rb").readline(MAX_LINE + 1)
            self._reply(conn, self._dispatch(line))
            if line and not line.endswith(b"\n"):  # permintaan tidak terbaca utuh (mis. kebesaran)
                drain_and_close(conn, deadline=deadline)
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
            if method in READ_METHODS:
                return self._limited(handler, params, self._read_slots)
            if method in SLOW_READ_METHODS:
                return self._limited(handler, params, self._slow_slots)
            return {"ok": True, "result": handler(params)}
        except (ProtocolError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            _log.exception("rpc handler failed")
            return {"ok": False, "error": "internal error; see the daemon log"}

    @staticmethod
    def _limited(
        handler: Handler, params: dict[str, object], slots: threading.BoundedSemaphore
    ) -> dict[str, object]:
        if not slots.acquire(blocking=False):
            return {"ok": False, "error": "daemon busy (read limit); try again"}
        try:
            return {"ok": True, "result": handler(params)}
        finally:
            slots.release()

    @staticmethod
    def _reply(conn: socket.socket, message: dict[str, object]) -> None:
        with contextlib.suppress(OSError):
            conn.sendall(encode(message))
