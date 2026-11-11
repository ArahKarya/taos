"""Server HTTP stdlib dengan batas koneksi serentak (review #138 M1) dan batas per sumber.

Dipakai dashboard (hanya-baca) dan webhook masuk (B54). Penjaga, semuanya tanpa antre:
- total koneksi serentak (`max_connections`) dan per alamat sumber (`max_per_ip`, IPv6 per /64):
  kelebihan langsung ditutup, sehingga satu klien tidak bisa menghabiskan semua slot;
- timeout per baca socket (atribut `timeout` kelas handler), ditambah **tenggat total** per
  koneksi (`deadline_s`): klien yang meneteskan satu baris header tiap beberapa detik tidak
  pernah melanggar timeout per baca, tetapi tetap diputus saat tenggat habis (review B54 M1).
"""

import contextlib
import socket
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

from taos.dashboard.auth import client_key


def _cut(conn: socket.socket) -> None:
    # Dipanggil timer: baca/tulis handler yang sedang menunggu langsung gagal dan thread selesai.
    with contextlib.suppress(OSError):
        conn.shutdown(socket.SHUT_RDWR)


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        max_connections: int,
        max_per_ip: int | None = None,
        deadline_s: float | None = None,
    ) -> None:
        self._slots = threading.BoundedSemaphore(max_connections)
        self._max_per_ip = max_per_ip or max_connections
        self._deadline_s = deadline_s
        self._per_ip: Counter[str] = Counter()
        self._per_ip_lock = threading.Lock()
        super().__init__(address, handler)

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
        key = client_key(str(cast("tuple[str, int]", client_address)[0]))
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

    def process_request_thread(self, request: object, client_address: object) -> None:
        conn = cast("socket.socket", request)
        key = client_key(str(cast("tuple[str, int]", client_address)[0]))
        timer = None
        if self._deadline_s is not None:
            timer = threading.Timer(self._deadline_s, _cut, args=(conn,))
            timer.daemon = True
            timer.start()
        try:
            super().process_request_thread(conn, client_address)
        finally:
            if timer is not None:
                timer.cancel()
            self._leave(key)
            self._slots.release()


class BoundedServer6(BoundedServer):
    address_family = socket.AF_INET6


def bounded_server(  # noqa: PLR0913 - batas keamanan, keyword-only
    host: str,
    port: int,
    handler: type[BaseHTTPRequestHandler],
    *,
    max_connections: int,
    max_per_ip: int | None = None,
    deadline_s: float | None = None,
) -> ThreadingHTTPServer:
    server_class = BoundedServer6 if ":" in host else BoundedServer
    return server_class(
        (host, port), handler, max_connections=max_connections, max_per_ip=max_per_ip,
        deadline_s=deadline_s,
    )  # fmt: skip
