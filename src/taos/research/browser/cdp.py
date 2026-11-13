"""Klien Chrome DevTools Protocol kecil lewat pipe (B65 §2): tanpa port TCP, tanpa dependensi.

Bingkai: satu pesan JSON diakhiri NUL; TAOS menulis ke fd 3 browser dan membaca fd 4-nya.
Semua pembacaan memakai `selectors` (bukan `select.select`, yang gagal untuk fd >= 1024) dengan
tenggat, jadi browser yang macet tidak bisa menahan
thread melewati anggaran. Event yang punya handler (mis. `Fetch.requestPaused`) langsung dilayani
saat menunggu balasan apa pun; event lain diantre (dibatasi) untuk `wait_for`.
"""

import contextlib
import json
import os
import selectors
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import cast

from taos.research.errors import ResearchError

MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_QUEUED_EVENTS = 2000
_READ_CHUNK = 65536
_WRITE_TIMEOUT_S = 5.0

Message = dict[str, object]
Handler = Callable[[Message], None]
Predicate = Callable[[Message], bool]


class PipeTransport:
    def __init__(
        self, read_fd: int, write_fd: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._read_fd = read_fd
        self._write_fd = write_fd
        self._clock = clock
        self._buffer = bytearray()
        self._ready: deque[Message] = deque()
        self._closed = False
        os.set_blocking(read_fd, False)
        os.set_blocking(write_fd, False)

    def send(self, message: Mapping[str, object]) -> None:
        data = memoryview(json.dumps(message, separators=(",", ":")).encode() + b"\0")
        end = self._clock() + _WRITE_TIMEOUT_S
        while data:
            left = end - self._clock()
            if not _ready(self._write_fd, selectors.EVENT_WRITE, max(0.0, left)):
                raise ResearchError("timeout", "browser is not reading its command pipe")
            try:
                written = os.write(self._write_fd, data)
            except BlockingIOError:
                continue
            except OSError:
                raise ResearchError("upstream_error", "browser pipe closed") from None
            data = data[written:]

    def receive(self, timeout_s: float) -> Message | None:
        """Pesan berikutnya, atau None bila tenggat habis tanpa pesan lengkap."""
        end = self._clock() + max(0.0, timeout_s)
        while not self._ready:
            left = end - self._clock()
            if left <= 0:
                return None
            if _ready(self._read_fd, selectors.EVENT_READ, left):
                self._read_some()
        return self._ready.popleft()

    def _read_some(self) -> None:
        try:
            chunk = os.read(self._read_fd, _READ_CHUNK)
        except BlockingIOError:
            return
        if not chunk:
            raise ResearchError("upstream_error", "browser pipe closed (browser exited)")
        self._buffer.extend(chunk)
        while (cut := self._buffer.find(b"\0")) >= 0:
            frame = bytes(self._buffer[:cut])
            del self._buffer[: cut + 1]
            self._ready.append(_decode(frame))
        if len(self._buffer) > MAX_MESSAGE_BYTES:
            raise ResearchError("upstream_error", "browser message too large")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for fd in (self._read_fd, self._write_fd):
            with contextlib.suppress(OSError):
                os.close(fd)


def _ready(fd: int, event: int, timeout_s: float) -> bool:
    """Tunggu fd siap; fd yang sudah ditutup/tidak sah = pipe browser tertutup."""
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(fd, event)
            return bool(selector.select(timeout_s))
    except (OSError, ValueError):
        raise ResearchError("upstream_error", "browser pipe closed") from None


def _decode(frame: bytes) -> Message:
    if len(frame) > MAX_MESSAGE_BYTES:
        raise ResearchError("upstream_error", "browser message too large")
    try:
        value: object = json.loads(frame)
    except ValueError:
        raise ResearchError("upstream_error", "unreadable browser message") from None
    if not isinstance(value, dict):
        raise ResearchError("upstream_error", "unreadable browser message")
    return cast("Message", value)


class CdpClient:
    def __init__(
        self, transport: PipeTransport, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._next_id = 0
        self._handlers: dict[str, Handler] = {}
        self._events: deque[Message] = deque(maxlen=MAX_QUEUED_EVENTS)

    def on(self, method: str, handler: Handler) -> None:
        self._handlers[method] = handler

    def notify(
        self, method: str, params: Mapping[str, object] | None = None, *, session: str | None = None
    ) -> int:
        """Kirim perintah tanpa menunggu balasan (balasannya diabaikan saat datang)."""
        self._next_id += 1
        message: Message = {"id": self._next_id, "method": method}
        if params is not None:
            message["params"] = dict(params)
        if session is not None:
            message["sessionId"] = session
        self._transport.send(message)
        return self._next_id

    def call(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        session: str | None = None,
        timeout_s: float,
    ) -> Message:
        wanted = self.notify(method, params, session=session)
        end = self._clock() + timeout_s
        while True:
            message = self._transport.receive(end - self._clock())
            if message is None:
                raise ResearchError("timeout", f"browser did not answer {method} in time")
            if message.get("id") == wanted:
                return _result(method, message)
            if "method" in message:
                self._dispatch(message)

    def wait_for(
        self, method: str, predicate: Predicate | None = None, *, timeout_s: float
    ) -> Message:
        for queued in list(self._events):
            if queued.get("method") == method and (predicate is None or predicate(queued)):
                self._events.remove(queued)
                return queued
        end = self._clock() + timeout_s
        while True:
            message = self._transport.receive(end - self._clock())
            if message is None:
                raise ResearchError("timeout", f"browser did not report {method} in time")
            if "method" not in message:
                continue
            matches = message.get("method") == method and method not in self._handlers
            if matches and (predicate is None or predicate(message)):
                return message
            self._dispatch(message)

    def drain(self, method: str) -> None:
        """Buang event antrean bernama `method` (mis. `load` dari navigasi sebelumnya)."""
        kept = [e for e in self._events if e.get("method") != method]
        self._events.clear()
        self._events.extend(kept)

    def pump(self, duration_s: float) -> int:
        """Layani event selama `duration_s`; kembalikan jumlah pesan yang datang."""
        end = self._clock() + duration_s
        count = 0
        while (message := self._transport.receive(end - self._clock())) is not None:
            count += 1
            if "method" in message:
                self._dispatch(message)
        return count

    def _dispatch(self, message: Message) -> None:
        handler = self._handlers.get(str(message.get("method")))
        if handler is not None:
            handler(message)
        else:
            self._events.append(message)


def _result(method: str, message: Message) -> Message:
    error = message.get("error")
    if isinstance(error, dict):
        text = cast("dict[str, object]", error).get("message")
        raise ResearchError("upstream_error", f"browser refused {method}: {text}")
    result = message.get("result")
    return cast("Message", result) if isinstance(result, dict) else {}
