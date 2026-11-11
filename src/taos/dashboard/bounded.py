"""Server HTTP stdlib dengan batas koneksi serentak (review #138 M1).

Dipakai dashboard (hanya-baca) dan webhook masuk (B54). Kelebihan koneksi langsung ditutup, tidak
antre; batas waktu per socket diatur lewat atribut `timeout` kelas handler.
"""

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        max_connections: int,
    ) -> None:
        self._slots = threading.BoundedSemaphore(max_connections)
        super().__init__(address, handler)

    def process_request(self, request: object, client_address: object) -> None:
        conn = cast("socket.socket", request)
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(conn)
            return
        try:
            super().process_request(conn, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: object, client_address: object) -> None:
        try:
            super().process_request_thread(cast("socket.socket", request), client_address)
        finally:
            self._slots.release()


class BoundedServer6(BoundedServer):
    address_family = socket.AF_INET6


def bounded_server(
    host: str, port: int, handler: type[BaseHTTPRequestHandler], *, max_connections: int
) -> ThreadingHTTPServer:
    server_class = BoundedServer6 if ":" in host else BoundedServer
    return server_class((host, port), handler, max_connections=max_connections)
