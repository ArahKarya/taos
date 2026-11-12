"""Server HTTP stdlib dengan batas koneksi serentak (review #138 M1) dan batas per sumber.

Dipakai dashboard (hanya-baca) dan webhook masuk (B54). Penjaga, semuanya tanpa antre:
- total koneksi serentak (`max_connections`) dan per alamat sumber (`max_per_ip`, IPv6 per /64):
  kelebihan langsung ditutup, sehingga satu klien tidak bisa menghabiskan semua slot;
- timeout per baca socket (atribut `timeout` kelas handler), ditambah **tenggat total** per
  koneksi (`deadline_s`): klien yang meneteskan satu baris header tiap beberapa detik tidak
  pernah melanggar timeout per baca, tetapi tetap diputus saat tenggat habis (review B54 M1).

Tambahan U1 (B58):
- **Stream SSE** punya kuota sendiri (`max_streams`, `max_streams_per_ip`). Koneksi masuk lewat
  jalur biasa (slot + tenggat 30 s berlaku sampai handler memutuskan route); baru setelah
  terautentikasi, `detach_for_stream()` memindahkannya ke kuota stream: slot biasa dilepas,
  tenggat biasa diganti tenggat stream. Permintaan biasa tidak kehilangan perlindungan apa pun.
- **TLS opsional**: handshake dikerjakan di thread pekerja (bukan di loop accept), di bawah
  tenggat per koneksi dan timeout handshake; handshake gagal/lambat hanya menutup koneksi itu
  (bukan percobaan token gagal).
"""

import contextlib
import logging
import socket
import ssl
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

from taos.dashboard.auth import client_key

_log = logging.getLogger("taos.dashboard")
HANDSHAKE_TIMEOUT_S = 10.0
type ContextSource = Callable[[], ssl.SSLContext]
type PeerFilter = Callable[[str, str], bool]  # (peer, alamat lokal socket) -> terima?


def _cut(state: "_Conn") -> None:
    # Dipanggil timer: baca/tulis handler yang sedang menunggu langsung gagal dan thread selesai.
    with contextlib.suppress(OSError, ValueError):
        state.sock.shutdown(socket.SHUT_RDWR)


@dataclass
class _Conn:
    """Status satu koneksi di thread pekerjanya. `sock` diganti socket TLS setelah handshake,
    agar timer tenggat memutus socket yang benar-benar dipakai."""

    sock: socket.socket
    key: str
    timer: threading.Timer | None = None
    stream: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def arm(self, seconds: float | None) -> None:
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
            self.timer = None
            if seconds is not None:
                self.timer = threading.Timer(seconds, _cut, args=(self,))
                self.timer.daemon = True
                self.timer.start()

    def disarm(self) -> None:
        self.arm(None)


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(  # noqa: PLR0913 - batas keamanan, keyword-only
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        max_connections: int,
        max_per_ip: int | None = None,
        deadline_s: float | None = None,
        max_streams: int = 0,
        max_streams_per_ip: int | None = None,
        stream_deadline_s: float | None = None,
        tls: ContextSource | None = None,
        handshake_timeout_s: float = HANDSHAKE_TIMEOUT_S,
        peer_filter: PeerFilter | None = None,
    ) -> None:
        self._peer_filter = peer_filter
        self._slots = threading.BoundedSemaphore(max_connections)
        self._max_per_ip = max_per_ip or max_connections
        self._deadline_s = deadline_s
        self._per_ip: Counter[str] = Counter()
        self._per_ip_lock = threading.Lock()
        self._max_streams = max_streams
        self._max_streams_per_ip = max_streams_per_ip or max_streams
        self._stream_deadline_s = stream_deadline_s
        self._streams: Counter[str] = Counter()
        self._tls = tls
        self._handshake_timeout_s = handshake_timeout_s
        self._local = threading.local()
        self.closing = threading.Event()
        super().__init__(address, handler)

    # --- kuota koneksi biasa --------------------------------------------------------------

    def _admit(self, key: str) -> bool:
        with self._per_ip_lock:
            if self._per_ip[key] >= self._max_per_ip:
                return False
            self._per_ip[key] += 1
            return True

    def _leave(self, key: str) -> None:
        with self._per_ip_lock:
            self._per_ip[key] -= 1
            if self._per_ip[key] <= 0:
                del self._per_ip[key]

    def process_request(self, request: object, client_address: object) -> None:
        conn = cast("socket.socket", request)
        peer = str(cast("tuple[str, int]", client_address)[0])
        if self._peer_filter is not None and not self._admit_peer(conn, peer):
            # Ditolak di jalur accept: tanpa thread, tanpa parse, tanpa jawaban.
            self.shutdown_request(conn)
            return
        key = client_key(peer)
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(conn)
            return
        if not self._admit(key):
            self._slots.release()
            self.shutdown_request(conn)
            return
        try:
            super().process_request(conn, client_address)
        except BaseException:
            self._leave(key)
            self._slots.release()
            raise

    def _admit_peer(self, conn: socket.socket, peer: str) -> bool:
        assert self._peer_filter is not None  # noqa: S101
        try:
            local = str(cast("tuple[str, int]", conn.getsockname())[0])
        except OSError:
            return False
        return self._peer_filter(peer, local)

    def process_request_thread(self, request: object, client_address: object) -> None:
        raw = cast("socket.socket", request)
        state = _Conn(raw, client_key(str(cast("tuple[str, int]", client_address)[0])))
        self._local.conn = state
        state.arm(self._deadline_s)
        try:
            sock = self._handshake(raw) if self._tls is not None else raw
            if sock is not None:
                state.sock = sock
                self.finish_request(sock, client_address)
        except Exception:
            self.handle_error(raw, cast("tuple[str, int]", client_address))
        finally:
            state.disarm()
            self.shutdown_request(state.sock)
            self._release(state)

    def _release(self, state: _Conn) -> None:
        if state.stream:
            with self._per_ip_lock:
                self._streams[state.key] -= 1
                if self._streams[state.key] <= 0:
                    del self._streams[state.key]
            return
        self._leave(state.key)
        self._slots.release()

    # --- TLS --------------------------------------------------------------------------------

    def _handshake(self, raw: socket.socket) -> ssl.SSLSocket | None:
        assert self._tls is not None  # noqa: S101
        timeout = self._handshake_timeout_s
        if self._deadline_s is not None:
            timeout = min(timeout, self._deadline_s)
        try:
            raw.settimeout(timeout)
            wrapped = self._tls().wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
        except (OSError, ssl.SSLError):
            return None
        try:
            wrapped.do_handshake()
        except (OSError, ssl.SSLError):
            # HTTP polos ke port TLS, klien lambat, atau sampah: tutup saja, tanpa log/hitungan.
            with contextlib.suppress(OSError):
                wrapped.close()
            return None
        return wrapped

    # --- stream SSE -----------------------------------------------------------------------

    def detach_for_stream(self) -> bool:
        """Pindahkan koneksi thread ini dari kuota biasa ke kuota stream; False = penuh."""
        state = cast("_Conn | None", getattr(self._local, "conn", None))
        if state is None or state.stream or self._max_streams <= 0:
            return False
        with self._per_ip_lock:
            total = sum(self._streams.values())
            if total >= self._max_streams or self._streams[state.key] >= self._max_streams_per_ip:
                return False
            self._streams[state.key] += 1
            state.stream = True
        state.arm(self._stream_deadline_s)
        self._leave(state.key)
        self._slots.release()
        return True

    def active_streams(self) -> int:
        with self._per_ip_lock:
            return sum(self._streams.values())

    def shutdown(self) -> None:
        self.closing.set()  # stream yang berjalan mengirim `bye` lalu menutup
        super().shutdown()


class BoundedServer6(BoundedServer):
    address_family = socket.AF_INET6


@dataclass(frozen=True)
class StreamLimits:
    max_streams: int = 0
    max_streams_per_ip: int | None = None
    deadline_s: float | None = None


def bounded_server(  # noqa: PLR0913 - batas keamanan, keyword-only
    host: str,
    port: int,
    handler: type[BaseHTTPRequestHandler],
    *,
    max_connections: int,
    max_per_ip: int | None = None,
    deadline_s: float | None = None,
    streams: StreamLimits | None = None,
    tls: ContextSource | None = None,
    peer_filter: PeerFilter | None = None,
) -> BoundedServer:
    server_class = BoundedServer6 if ":" in host else BoundedServer
    limits = streams or StreamLimits()
    return server_class(
        (host, port), handler, max_connections=max_connections, max_per_ip=max_per_ip,
        deadline_s=deadline_s, max_streams=limits.max_streams,
        max_streams_per_ip=limits.max_streams_per_ip, stream_deadline_s=limits.deadline_s,
        tls=tls, peer_filter=peer_filter,
    )  # fmt: skip
