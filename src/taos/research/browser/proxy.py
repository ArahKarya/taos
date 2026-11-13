"""Proxy egress per sesi browser (B65, penutup risiko WebSocket/WebRTC dan DNS rebinding).

Chromium dijalankan dengan `--proxy-server=http://127.0.0.1:<port>` dan
`--proxy-bypass-list=<-loopback>`, sehingga SEMUA koneksi keluar (http, https, ws, wss, juga ke
loopback) lewat sini. Lapisan CDP `Fetch` tetap yang pertama (metode, allowlist dokumen); proxy ini
lapisan alamat yang tidak bisa dilewati:

- host di-resolve oleh proxy sendiri lewat `AddressGuard` (Chromium tidak me-resolve nama tujuan
  saat memakai proxy HTTP), setiap alamat hasil resolve harus publik, port hanya 80/443;
- koneksi dibuka ke alamat yang SUDAH dicek dan di-cache sesi, tidak pernah resolusi kedua;
- HTTP polos hanya GET/HEAD absolute-form, satu request per koneksi; CONNECT untuk TLS/wss;
- batas jumlah koneksi, byte per sesi, waktu diam, ukuran kepala; semua ditutup saat sesi selesai.
"""

import contextlib
import select
import socket
import threading
from collections.abc import Callable

from taos.research.browser.hosts import AddressGuard
from taos.research.browser.proxy_http import MAX_HEAD_BYTES, ProxyRequest, parse_head, response
from taos.research.errors import ResearchError

Connector = Callable[[str, int, float], socket.socket]
LOOPBACK = "127.0.0.1"
_CHUNK = 65536
_ACCEPT_POLL_S = 0.2


def _connect(address: str, port: int, timeout_s: float) -> socket.socket:
    return socket.create_connection((address, port), timeout=timeout_s)


class _Budget:
    def __init__(self, limit: int) -> None:
        self._left = limit
        self._lock = threading.Lock()

    def take(self, amount: int) -> bool:
        with self._lock:
            if amount > self._left:
                self._left = 0
                return False
            self._left -= amount
            return True


class _RefusedError(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class EgressProxy:
    def __init__(  # noqa: PLR0913 - batas eksplisit, semua keyword-only
        self,
        guard: AddressGuard,
        *,
        connector: Connector = _connect,
        max_connections: int = 32,
        max_bytes: int = 64 * 1024 * 1024,
        idle_timeout_s: float = 20.0,
        head_timeout_s: float = 10.0,
    ) -> None:
        self.address = LOOPBACK
        self.port = 0
        self.refused: list[str] = []
        self.connected: list[tuple[str, str, int]] = []  # (host, alamat yang dicek, port)
        self._guard = guard
        self._connector = connector
        self._slots = threading.BoundedSemaphore(max_connections)
        self._budget = _Budget(max_bytes)
        self._idle_s = idle_timeout_s
        self._head_s = head_timeout_s
        self._closing = threading.Event()
        self._lock = threading.Lock()
        self._sockets: set[socket.socket] = set()
        self._threads: list[threading.Thread] = []
        self._listener: socket.socket | None = None

    # --- siklus hidup ----------------------------------------------------------------------

    def start(self) -> int:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind((LOOPBACK, 0))
        listener.listen(64)
        listener.settimeout(_ACCEPT_POLL_S)
        self._listener = listener
        self.port = int(listener.getsockname()[1])
        self._spawn(self._accept_loop)
        return self.port

    def close(self) -> None:
        self._closing.set()
        if self._listener is not None:
            with contextlib.suppress(OSError):
                self._listener.close()
        with self._lock:
            sockets = list(self._sockets)
        for sock in sockets:
            _shut(sock)
        for thread in list(self._threads):
            thread.join(timeout=2.0)

    def _spawn(self, target: Callable[..., None], *args: object) -> None:
        thread = threading.Thread(target=target, args=args, name="taos-egress", daemon=True)
        with self._lock:
            self._threads = [t for t in self._threads if t.is_alive()]
            self._threads.append(thread)
        thread.start()

    def _track(self, sock: socket.socket) -> None:
        with self._lock:
            self._sockets.add(sock)
        if self._closing.is_set():
            _shut(sock)

    def _forget(self, sock: socket.socket) -> None:
        with self._lock:
            self._sockets.discard(sock)
        _shut(sock)

    def _accept_loop(self) -> None:
        listener = self._listener
        while listener is not None and not self._closing.is_set():
            try:
                client, _peer = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if not self._slots.acquire(blocking=False):
                self._note("connection limit")
                with contextlib.suppress(OSError):
                    client.sendall(response(503, "Too Many Connections"))
                _shut(client)
                continue
            self._track(client)
            self._spawn(self._handle, client)

    # --- satu koneksi klien ----------------------------------------------------------------

    def _handle(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            request, rest = self._read_request(client)
            upstream = self._open(request)
            if request.tunnel:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            first = rest if request.tunnel else request.head + rest
            if first:
                upstream.sendall(first)
            self._relay(client, upstream)
        except _RefusedError as refusal:
            self._note(refusal.reason)
            with contextlib.suppress(OSError):
                client.sendall(response(refusal.status, "Refused"))
        except OSError:
            pass
        finally:
            if upstream is not None:
                self._forget(upstream)
            self._forget(client)
            self._slots.release()

    def _read_request(self, client: socket.socket) -> tuple[ProxyRequest, bytes]:
        client.settimeout(self._head_s)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = client.recv(_CHUNK)
            if not chunk:
                raise _RefusedError(400, "connection closed before request")
            data += chunk
            if len(data) > MAX_HEAD_BYTES:
                raise _RefusedError(431, "request head too large")
        head, _sep, rest = data.partition(b"\r\n\r\n")
        try:
            return parse_head(head), rest
        except ResearchError as failure:
            raise _RefusedError(_status(failure), failure.message) from None

    def _open(self, request: ProxyRequest) -> socket.socket:
        try:
            address = self._guard.vet(request.host, request.port)
        except ResearchError as failure:
            raise _RefusedError(_status(failure), failure.message) from None
        try:
            upstream = self._connector(address, request.port, self._head_s)
        except OSError:
            raise _RefusedError(502, f"cannot connect to {request.host}") from None
        self._track(upstream)
        with self._lock:
            self.connected.append((request.host, address, request.port))
        return upstream

    def _relay(self, client: socket.socket, upstream: socket.socket) -> None:
        peers = {client: upstream, upstream: client}
        for sock in peers:
            sock.settimeout(self._idle_s)
        while not self._closing.is_set():
            readable, _w, _x = select.select(list(peers), [], [], self._idle_s)
            if not readable:
                return  # diam terlalu lama
            for sock in readable:
                data = sock.recv(_CHUNK)
                if not data:
                    return
                if not self._budget.take(len(data)):
                    self._note("session byte budget exhausted")
                    return
                peers[sock].sendall(data)

    def _note(self, reason: str) -> None:
        with self._lock:
            self.refused.append(reason[:200])


def _status(failure: ResearchError) -> int:
    if failure.message.startswith("blocked"):
        return 403
    return 502 if failure.code == "upstream_error" else 400


def _shut(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()
