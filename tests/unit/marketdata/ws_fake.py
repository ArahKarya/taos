"""Server WebSocket palsu di 127.0.0.1 (port ephemeral) untuk test stream tanpa jaringan nyata.

Server berjalan di thread sendiri dengan event loop sendiri, seperti klien stream TAOS, supaya
test menguji socket sungguhan (handshake, frame, close) tanpa menyentuh bursa.
"""

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Self

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed


def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeStreamServer:
    def __init__(self) -> None:
        self.connections: list[ServerConnection] = []
        self.received: list[tuple[int, str]] = []  # (indeks koneksi, pesan teks)
        self.paths: list[str] = []
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="fake-ws-server")
        self._server: Server | None = None
        self.url = ""

    def __enter__(self) -> Self:
        self._thread.start()
        self._server = self._call(self._start())
        port = next(iter(self._server.sockets)).getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}"
        return self

    def __exit__(self, *_exc: object) -> None:
        self._call(self._shutdown())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)
        self._loop.close()

    # --- kendali dari thread test ------------------------------------------------------------

    def send(self, index: int, text: str) -> None:
        self._call(self.connections[index].send(text))

    def broadcast(self, text: str) -> None:
        for index, conn in enumerate(self.connections):
            if conn.state.name == "OPEN":
                self.send(index, text)

    def kill(self, index: int) -> None:
        self._call(self.connections[index].close())

    def open_count(self) -> int:
        return sum(1 for conn in self.connections if conn.state.name == "OPEN")

    def messages(self, index: int) -> list[str]:
        return [text for i, text in self.received if i == index]

    # --- di loop server ------------------------------------------------------------------------

    def _call[T](self, coro: Coroutine[object, object, T]) -> T:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(5)

    async def _start(self) -> Server:
        return await serve(self._handler, "127.0.0.1", 0, max_size=None)

    async def _shutdown(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handler(self, conn: ServerConnection) -> None:
        index = len(self.connections)
        self.connections.append(conn)
        self.paths.append(conn.request.path if conn.request is not None else "")
        try:
            async for message in conn:
                self.received.append((index, str(message)))
        except ConnectionClosed:
            pass
