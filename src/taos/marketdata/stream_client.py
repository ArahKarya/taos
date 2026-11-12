"""Klien WebSocket publik di thread sendiri dengan event loop asyncio sendiri (B51).

Sisa TAOS sinkron/berbasis thread, jadi stream diisolasi: satu thread = satu loop = satu koneksi.
Klien hanya menjaga koneksi (subscribe ulang, ping aplikasi, reconnect dengan backoff eksponensial
ber-jitter dan batas atas) lalu menyerahkan quote ke callback; keputusan segar/basi dan fallback
REST ada di `StreamingPriceFeed`.

Koneksi dianggap mati dan diulang bila: server menutup, ping/pong level WebSocket gagal (library
`websockets`), tidak ada pesan selama `idle_timeout_s`, pesan melebihi `MAX_MESSAGE_BYTES`, atau
umur koneksi mendekati batas 24 jam bursa (diputus lebih dulu agar terkendali).
"""

import asyncio
import contextlib
import logging
import random
import threading
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol, cast

from websockets.asyncio.client import connect

from taos.domain.types import PriceQuote
from taos.marketdata.stream_codecs import StreamCodec

_log = logging.getLogger("taos.marketdata")
MAX_MESSAGE_BYTES = 64 * 1024  # bbo/bookTicker < 1 KiB; batas mencegah memori dibanjiri
DAY_S = 24 * 3600
# RecursionError: JSON bersarang dalam di bawah batas ukuran; OSError: jam di luar rentang OS.
_MALFORMED = (ValueError, KeyError, TypeError, ArithmeticError, RecursionError, OSError)


class StreamConnection(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


Connector = Callable[[str], AbstractAsyncContextManager[StreamConnection]]
QuoteSink = Callable[[list[PriceQuote]], None]


def default_connector(url: str) -> AbstractAsyncContextManager[StreamConnection]:
    # ping_interval/ping_timeout: koneksi setengah mati terdeteksi walau server tidak menutup.
    session = connect(
        url,
        max_size=MAX_MESSAGE_BYTES,
        open_timeout=10,
        ping_interval=20,
        ping_timeout=20,
        close_timeout=2,
    )
    return cast("AbstractAsyncContextManager[StreamConnection]", session)


@dataclass(frozen=True)
class Backoff:
    base_s: float = 0.5
    cap_s: float = 30.0

    def delay(self, attempt: int, jitter: float) -> float:
        # Equal jitter: setengah tetap, setengah acak; tidak pernah nol sehingga tidak spin.
        ceiling = min(self.cap_s, self.base_s * 2 ** min(attempt, 30))
        return ceiling * (0.5 + jitter / 2)


@dataclass(frozen=True)
class StreamSettings:
    idle_timeout_s: float = 30.0
    connect_timeout_s: float = 15.0  # handshake (TCP+TLS+WS) yang lebih lama = gagal konek
    keepalive_s: float = 20.0  # ping aplikasi (Hyperliquid memutus setelah 60 s diam)
    max_connection_age_s: float = DAY_S - 1800  # putus sendiri sebelum bursa memutus di 24 jam
    backoff: Backoff = field(default_factory=Backoff)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _noop() -> None:
    return None


class StreamClient:
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        codec: StreamCodec,
        on_quotes: QuoteSink,
        *,
        name: str,
        settings: StreamSettings | None = None,
        connector: Connector = default_connector,
        clock: Callable[[], datetime] = _utcnow,
        jitter: Callable[[], float] = random.random,
        on_disconnect: Callable[[], None] = _noop,
    ) -> None:
        self._codec = codec
        self._sink = on_quotes
        self._on_disconnect = on_disconnect
        self._name = name
        self._settings = settings or StreamSettings()
        self._connector = connector
        self._clock = clock
        self._jitter = jitter
        self._connected = threading.Event()
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self.connections = 0  # koneksi yang berhasil dibuka (test/observabilitas)
        self.failures = 0  # gagal konek/putus beruntun sejak quote valid terakhir
        self.malformed = 0
        self._warned_malformed = False
        self._delivered = False

    @property
    def url(self) -> str:
        return self._codec.url

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return  # thread lama (mis. stop yang join-nya habis waktu) belum selesai
        self._stopping.clear()
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._thread_main, name=f"taos-stream-{self._name}", daemon=True
        )
        self._thread.start()
        self._ready.wait(5)

    def stop(self, timeout: float = 5.0) -> None:
        # Bendera dulu: _main memeriksanya setelah task terpasang, jadi stop yang datang sebelum
        # task ada tetap menghentikan loop.
        self._stopping.set()
        loop, task, thread = self._loop, self._task, self._thread
        if loop is not None and task is not None:
            with contextlib.suppress(RuntimeError):  # loop sudah selesai
                loop.call_soon_threadsafe(task.cancel)
        if thread is not None:
            thread.join(timeout)
            if not thread.is_alive():
                self._thread = None  # masih hidup: referensi disimpan agar start() tidak dobel
        self._set_disconnected()

    # --- di thread stream ----------------------------------------------------------------------

    def _thread_main(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._task = cast("asyncio.Task[None]", asyncio.current_task())
        self._ready.set()
        attempt = 0
        try:
            while not self._stopping.is_set():
                healthy = await self._session()
                attempt = 0 if healthy else attempt + 1
                await asyncio.sleep(self._settings.backoff.delay(attempt, self._jitter()))
        except asyncio.CancelledError:
            pass  # stop(): keluar bersih, koneksi ditutup oleh context manager
        finally:
            self._set_disconnected()
            self._loop = None
            self._task = None

    async def _session(self) -> bool:
        """Satu koneksi sampai putus. True bila sempat mengirim quote valid (reset backoff)."""
        self._codec.reset()  # jam/urutan dari koneksi lama tidak dibawa
        self._delivered = False
        opened = False
        try:
            async with asyncio.timeout(self._settings.max_connection_age_s):
                async with contextlib.AsyncExitStack() as stack:
                    async with asyncio.timeout(self._settings.connect_timeout_s):
                        conn = await stack.enter_async_context(self._connector(self._codec.url))
                    opened = True
                    await self._serve(conn)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            if opened:
                _log.info("%s stream: reconnecting (idle or max connection age)", self._name)
            else:
                self._failure("connect timeout after %ss", self._settings.connect_timeout_s)
        except Exception as exc:
            self._failure("disconnected: %s: %s", type(exc).__name__, str(exc)[:200])
        finally:
            self._set_disconnected()
        return self._delivered

    def _failure(self, message: str, *args: object) -> None:
        self.failures += 1
        # Peringatan pada kegagalan pertama dan tiap 10 berikutnya: terlihat tanpa membanjiri log.
        warn = self.failures == 1 or self.failures % 10 == 0
        level = logging.WARNING if warn else logging.DEBUG
        template = "%s stream (failure %d): " + message
        _log.log(level, template, self._name, self.failures, *args)

    def _set_disconnected(self) -> None:
        self._connected.clear()
        self._on_disconnect()  # quote stream lama dibuang: tidak dibawa ke koneksi berikutnya

    async def _serve(self, conn: StreamConnection) -> None:
        self.connections += 1
        self._warned_malformed = False
        for message in self._codec.subscriptions():
            await conn.send(message)
        self._connected.set()
        keepalive = asyncio.create_task(self._keepalive(conn))
        try:
            while True:
                async with asyncio.timeout(self._settings.idle_timeout_s):
                    raw = await conn.recv()
                if self._handle(raw) and not self._delivered:
                    self._delivered = True
                    self.failures = 0  # episode putus berakhir: putus berikutnya diperingatkan
        finally:
            keepalive.cancel()

    async def _keepalive(self, conn: StreamConnection) -> None:
        message = self._codec.keepalive
        if message is None:
            return
        # Kirim gagal = koneksi sudah putus; recv() di loop utama yang melaporkan dan reconnect.
        with contextlib.suppress(Exception):
            while True:
                await asyncio.sleep(self._settings.keepalive_s)
                await conn.send(message)

    def _handle(self, raw: str | bytes) -> bool:
        try:
            quotes = self._codec.parse(raw, self._clock())
        except _MALFORMED as exc:
            self.malformed += 1
            # Satu peringatan per koneksi; sisanya debug agar log tidak banjir.
            level = logging.DEBUG if self._warned_malformed else logging.WARNING
            self._warned_malformed = True
            _log.log(level, "%s stream: skipped malformed message: %s", self._name,
                     str(exc)[:200])  # fmt: skip
            return False
        if quotes:
            self._sink(quotes)
        return bool(quotes)
