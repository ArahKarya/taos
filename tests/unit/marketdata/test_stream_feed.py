"""Feed WebSocket dengan fallback REST (B51, FR-MD-01/05) terhadap server WebSocket lokal.

Tanpa jaringan nyata: server `websockets` di 127.0.0.1 port ephemeral (`ws_fake`).
"""

import asyncio
import json
import logging
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import PriceQuote
from taos.marketdata.feed import PriceFeed
from taos.marketdata.source import MarketDataError
from taos.marketdata.stream_client import Backoff, StreamClient, StreamSettings
from taos.marketdata.stream_codecs import BinanceBookTickerCodec, HyperliquidBboCodec
from taos.marketdata.stream_feed import StreamingPriceFeed
from tests.unit.marketdata.ws_fake import FakeStreamServer, wait_until

D = Decimal
T0 = datetime(2026, 11, 11, 12, tzinfo=UTC)
SYMBOL = "BTC/USDC:USDC"
FAST = StreamSettings(idle_timeout_s=5, keepalive_s=5, backoff=Backoff(base_s=0.01, cap_s=0.05))


class Clock:
    def __init__(self) -> None:
        self.now = T0
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += timedelta(seconds=seconds)


class RestSource:
    venue = "hyperliquid"

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.calls: list[str] = []
        self.fail = False

    def quote(self, symbol: str) -> PriceQuote:
        self.calls.append(symbol)
        if self.fail:
            raise MarketDataError("down", transient=True)
        now = self.clock()
        return PriceQuote("hyperliquid", symbol, D(1), D(2), D("1.5"), now, now)


def bbo(time: datetime, bid: str = "100.5", ask: str = "100.7", coin: str = "BTC") -> str:
    data = {"coin": coin, "time": int(time.timestamp() * 1000),
            "bbo": [{"px": bid, "sz": "1", "n": 1}, {"px": ask, "sz": "1", "n": 1}]}  # fmt: skip
    return json.dumps({"channel": "bbo", "data": data})


@pytest.fixture
def server() -> Iterator[FakeStreamServer]:
    with FakeStreamServer() as fake:
        yield fake


def make_feed(
    server: FakeStreamServer, clock: Clock, source: RestSource, *, name: str = "agent",
    settings: StreamSettings = FAST,
) -> StreamingPriceFeed:  # fmt: skip
    codec = HyperliquidBboCodec([SYMBOL], server.url)
    return StreamingPriceFeed(source, [SYMBOL], codec, poll_interval_s=60,
                              stream_stale_after=timedelta(seconds=5), clock=clock, name=name,
                              settings=settings)  # fmt: skip


def stream_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("taos-stream")]


def test_quotes_update_from_stream_and_rest_is_idle(server: FakeStreamServer) -> None:
    clock = Clock()
    source = RestSource(clock)
    feed = make_feed(server, clock, source)
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        assert wait_until(lambda: len(server.messages(0)) >= 1)
        assert json.loads(server.messages(0)[0])["subscription"] == {"type": "bbo", "coin": "BTC"}
        server.send(0, bbo(T0))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert (quote.bid, quote.ask) == (D("100.5"), D("100.7"))
        assert not feed.is_stale(SYMBOL, timedelta(seconds=5))
        source.calls.clear()
        feed.poll_once()
        assert source.calls == []  # stream sehat: REST tidak dipanggil
        assert feed.transport() == "websocket"
    finally:
        feed.stop()


def test_malformed_messages_are_skipped_and_stream_continues(server: FakeStreamServer) -> None:
    clock = Clock()
    feed = make_feed(server, clock, RestSource(clock))
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        for raw in (
            "garbage",
            bbo(T0, bid="NaN"),
            json.dumps(
                {
                    "channel": "bbo",
                    "data": {
                        "coin": "BTC",
                        "time": 1,
                        "bbo": [{"px": 1.5, "sz": "1", "n": 1}, {"px": "2", "sz": "1", "n": 1}],
                    },
                }
            ),
        ):
            server.send(0, raw)  # fmt: skip
        server.send(0, bbo(T0, bid="7", ask="8"))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D(7)
        assert feed.client.malformed == 3
        assert feed.client.connections == 1  # pesan rusak tidak memutus koneksi
    finally:
        feed.stop()


def test_staleness_falls_back_to_rest_then_recovers(
    server: FakeStreamServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "taos.marketdata")
    clock = Clock()
    source = RestSource(clock)
    feed = make_feed(server, clock, source)
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        server.send(0, bbo(T0))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        feed.poll_once()
        clock.advance(6)  # stream diam: quote lebih tua dari stream_stale_after
        assert not feed.stream_fresh(SYMBOL)
        source.calls.clear()
        feed.poll_once()
        assert source.calls == [SYMBOL]
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D(1)  # dari REST, bukan stream basi
        assert feed.transport() == "rest (stream stale: BTC/USDC:USDC)"
        feed.poll_once()  # episode yang sama: tidak ada log ulang
        server.send(0, bbo(clock()))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        source.calls.clear()
        feed.poll_once()
        assert source.calls == []
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D("100.5")
    finally:
        feed.stop()
    switches = [r.getMessage() for r in caplog.records if "transport" in r.getMessage()]
    assert switches == [
        "agent feed BTC/USDC:USDC: market data transport rest -> websocket",
        "agent feed BTC/USDC:USDC: market data transport websocket -> rest (stream stale or down)",
        "agent feed BTC/USDC:USDC: market data transport rest -> websocket",
    ]


def test_stale_stream_quote_is_never_served_as_fresh(server: FakeStreamServer) -> None:
    clock = Clock()
    source = RestSource(clock)
    source.fail = True  # REST juga gagal: tidak ada harga segar sama sekali
    feed = make_feed(server, clock, source)
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        server.send(0, bbo(T0))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        clock.advance(11)
        feed.poll_once()
        assert feed.is_stale(SYMBOL, timedelta(seconds=10))
        assert feed.stale_symbols() == ()  # alert 120 s belum lewat
    finally:
        feed.stop()


def test_disconnected_stream_quotes_are_not_used(server: FakeStreamServer) -> None:
    clock = Clock()
    source = RestSource(clock)
    settings = StreamSettings(idle_timeout_s=5, backoff=Backoff(base_s=30, cap_s=30))
    feed = make_feed(server, clock, source, settings=settings)
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        server.send(0, bbo(T0 + timedelta(seconds=1)))  # lebih baru dari REST
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        server.kill(0)
        assert wait_until(lambda: not feed.client.connected)
        assert not feed.stream_fresh(SYMBOL)
        feed.poll_once()
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D(1)  # REST, walau quote stream lama lebih baru
        assert feed.transport() == "rest (stream down)"
    finally:
        feed.stop()


def test_reconnect_and_resubscribe_after_server_close(server: FakeStreamServer) -> None:
    clock = Clock()
    feed = make_feed(server, clock, RestSource(clock))
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        server.kill(0)
        assert wait_until(lambda: len(server.connections) == 2 and server.open_count() == 1)
        assert wait_until(lambda: len(server.messages(1)) >= 1)
        assert json.loads(server.messages(1)[0])["method"] == "subscribe"
        server.send(1, bbo(T0, bid="9", ask="10"))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        assert feed.client.connections == 2
    finally:
        feed.stop()


def test_silent_connection_is_dropped_and_reconnected(server: FakeStreamServer) -> None:
    clock = Clock()
    settings = StreamSettings(idle_timeout_s=0.2, keepalive_s=5, backoff=Backoff(0.01, 0.05))
    feed = make_feed(server, clock, RestSource(clock), settings=settings)
    feed.start()
    try:
        assert wait_until(lambda: len(server.connections) >= 2)
    finally:
        feed.stop()


def test_keepalive_ping_is_sent(server: FakeStreamServer) -> None:
    clock = Clock()
    settings = StreamSettings(idle_timeout_s=5, keepalive_s=0.05, backoff=Backoff(0.01, 0.05))
    feed = make_feed(server, clock, RestSource(clock), settings=settings)
    feed.start()
    try:
        assert wait_until(lambda: '{"method": "ping"}' in server.messages(0))
    finally:
        feed.stop()


def test_oversized_message_drops_connection_and_reconnects(server: FakeStreamServer) -> None:
    clock = Clock()
    feed = make_feed(server, clock, RestSource(clock))
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        server.send(0, "x" * (1024 * 1024))
        assert wait_until(lambda: feed.client.connections == 2)
    finally:
        feed.stop()


def test_guardian_has_its_own_connection(server: FakeStreamServer) -> None:
    clock = Clock()
    settings = StreamSettings(idle_timeout_s=5, backoff=Backoff(base_s=30, cap_s=30))
    agent = make_feed(server, clock, RestSource(clock), name="agent", settings=settings)
    guardian = make_feed(server, clock, RestSource(clock), name="guardian", settings=settings)
    agent.start()
    assert wait_until(lambda: server.open_count() == 1)
    guardian.start()
    try:
        assert wait_until(lambda: server.open_count() == 2)
        server.kill(0)  # koneksi agent macet/putus
        assert wait_until(lambda: not agent.client.connected)
        server.send(1, bbo(T0, bid="50", ask="51"))
        assert wait_until(lambda: guardian.stream_fresh(SYMBOL))
        assert not agent.stream_fresh(SYMBOL)
        quote = guardian.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D(50)
    finally:
        agent.stop()
        guardian.stop()


def test_clean_shutdown_leaves_no_threads(server: FakeStreamServer) -> None:
    clock = Clock()
    feed = make_feed(server, clock, RestSource(clock))
    feed.start()
    assert wait_until(lambda: server.open_count() == 1)
    feed.stop()
    assert stream_threads() == []
    assert not feed.running
    assert wait_until(lambda: server.open_count() == 0)
    feed.stop()  # idempoten


def test_stop_while_reconnect_backoff_is_waiting() -> None:
    # Port tertutup: koneksi gagal, klien menunggu backoff panjang; stop tetap cepat.
    clock = Clock()
    codec = HyperliquidBboCodec([SYMBOL], "ws://127.0.0.1:9")
    settings = StreamSettings(backoff=Backoff(60, 60))
    client = StreamClient(codec, lambda _q: None, name="t", settings=settings, clock=clock)
    client.start()
    assert wait_until(lambda: client.failures >= 1)
    client.stop(timeout=2)
    assert stream_threads() == []


def test_binance_feed_over_socket(server: FakeStreamServer) -> None:
    clock = Clock()
    source = RestSource(clock)
    codec = BinanceBookTickerCodec(["BTC/USDT"], server.url)
    feed = StreamingPriceFeed(source, ["BTC/USDT"], codec, poll_interval_s=60,
                              stream_stale_after=timedelta(seconds=5), clock=clock, name="agent",
                              settings=FAST)  # fmt: skip
    feed.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        assert server.paths[0] == "/stream?streams=btcusdt@bookTicker/btcusdt@ticker"
        e_ms = int(T0.timestamp() * 1000)
        server.send(0, json.dumps({"stream": "btcusdt@ticker", "data": {
            "E": e_ms, "s": "BTCUSDT", "b": "10.1", "a": "10.2"}}))  # fmt: skip
        server.send(0, json.dumps({"stream": "btcusdt@bookTicker", "data": {
            "s": "BTCUSDT", "b": "10.3", "a": "10.4"}}))  # fmt: skip
        assert wait_until(lambda: (q := feed.latest("BTC/USDT")) is not None and q.bid == D("10.3"))
    finally:
        feed.stop()


def test_plain_price_feed_reports_rest_transport() -> None:
    clock = Clock()
    feed = PriceFeed(RestSource(clock), [SYMBOL], clock=clock)
    assert feed.transport() == "rest"


def _connected_feed(server: FakeStreamServer, clock: Clock, source: RestSource,
                    **kwargs: object) -> StreamingPriceFeed:  # fmt: skip
    feed = make_feed(server, clock, source, **kwargs)  # type: ignore[arg-type]
    feed.start()
    assert wait_until(lambda: server.open_count() == 1 and feed.client.connected)
    return feed


def test_far_future_stream_event_falls_back_to_rest_then_recovers(
    server: FakeStreamServer,
) -> None:
    # H1: satu pesan bertanggal jauh ke depan tidak boleh membekukan harga yang "segar".
    clock = Clock()
    source = RestSource(clock)
    feed = _connected_feed(server, clock, source)
    try:
        server.send(0, bbo(T0 + timedelta(hours=1), bid="99", ask="100"))
        assert wait_until(lambda: feed.client.malformed == 1)
        assert not feed.stream_fresh(SYMBOL)
        source.calls.clear()
        feed.poll_once()
        assert source.calls == [SYMBOL]  # REST tetap di-poll selama itu
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D(1)
        server.send(0, bbo(T0, bid="7", ask="8"))  # event yang benar diterima lagi
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D(7)
    finally:
        feed.stop()


def _future_quote(seconds: float) -> PriceQuote:
    ts = T0 + timedelta(seconds=seconds)
    return PriceQuote("hyperliquid", SYMBOL, D(99), D(100), D("99.5"), ts, T0)


def test_future_dated_stream_quote_is_never_fresh_nor_served(server: FakeStreamServer) -> None:
    # H1 (b)-(d), lapis feed: walau codec dilewati, umur negatif bukan "segar".
    clock = Clock()
    source = RestSource(clock)
    source.fail = True
    feed = _connected_feed(server, clock, source)
    try:
        feed._on_stream([_future_quote(3600)])  # pyright: ignore[reportPrivateUsage]
        assert not feed.stream_fresh(SYMBOL)
        assert feed.latest(SYMBOL) is None  # tidak dilayani; REST juga gagal
        assert feed.is_stale(SYMBOL, timedelta(seconds=10))
        assert SYMBOL in feed._due_symbols()  # pyright: ignore[reportPrivateUsage]
        source.fail = False
        feed.poll_once()
        quote = feed.latest(SYMBOL)
        assert quote is not None
        assert quote.bid == D(1)  # REST, bukan quote masa depan yang lebih "baru"
        feed._on_stream([_future_quote(1)])  # pyright: ignore[reportPrivateUsage]
        assert feed.stream_fresh(SYMBOL)  # skew kecil dalam toleransi tetap diterima
    finally:
        feed.stop()


class FutureRestSource(RestSource):
    def quote(self, symbol: str) -> PriceQuote:
        self.calls.append(symbol)
        ahead = self.clock() + timedelta(hours=1)
        return PriceQuote("hyperliquid", symbol, D(1), D(2), D("1.5"), ahead, self.clock())


def test_negative_age_is_stale_on_the_streaming_feed(server: FakeStreamServer) -> None:
    # H1 (d): jalur is_stale generik tidak boleh menganggap umur negatif sebagai segar, walau
    # quote itu datang dari REST (jam sumber tak dipercaya = basi, fail-closed).
    clock = Clock()
    feed = make_feed(server, clock, FutureRestSource(clock))
    feed.poll_once()
    assert feed.latest(SYMBOL) is not None
    assert feed.is_stale(SYMBOL, timedelta(seconds=10))
    assert feed.stale_symbols() == (SYMBOL,)  # jam tak dipercaya juga diberitahukan ke operator


def test_stream_quotes_are_dropped_on_disconnect(server: FakeStreamServer) -> None:
    clock = Clock()
    settings = StreamSettings(idle_timeout_s=5, backoff=Backoff(base_s=0.01, cap_s=0.05))
    feed = _connected_feed(server, clock, RestSource(clock), settings=settings)
    try:
        server.send(0, bbo(T0))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        server.kill(0)
        assert wait_until(lambda: len(server.connections) == 2 and feed.client.connected)
        assert not feed.stream_fresh(SYMBOL)  # quote koneksi lama tidak dibawa
    finally:
        feed.stop()


def test_deeply_nested_message_is_skipped_without_dropping_connection(
    server: FakeStreamServer,
) -> None:
    clock = Clock()
    feed = _connected_feed(server, clock, RestSource(clock))
    try:
        server.send(0, '{"a": ' + "[" * 20_000 + "]" * 20_000 + "}")
        server.send(0, bbo(T0))
        assert wait_until(lambda: feed.stream_fresh(SYMBOL))
        assert feed.client.malformed == 1
        assert feed.client.connections == 1
    finally:
        feed.stop()


class _RecursingCodec(HyperliquidBboCodec):
    def parse(self, raw: str | bytes, received: datetime) -> list[PriceQuote]:
        if raw == "deep":
            raise RecursionError("maximum recursion depth exceeded")
        return super().parse(raw, received)


def test_client_treats_recursion_error_as_malformed(server: FakeStreamServer) -> None:
    # M4 lapis kedua: codec mana pun yang kena RecursionError tidak memutus koneksi.
    received: list[PriceQuote] = []
    codec = _RecursingCodec([SYMBOL], server.url)
    client = StreamClient(codec, received.extend, name="t", settings=FAST, clock=Clock())
    client.start()
    try:
        assert wait_until(lambda: server.open_count() == 1 and client.connected)
        server.send(0, "deep")
        server.send(0, bbo(T0))
        assert wait_until(lambda: len(received) == 1)
        assert client.malformed == 1
        assert client.connections == 1
    finally:
        client.stop()


class _HangingConnect:
    async def __aenter__(self) -> object:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def __aexit__(self, *_exc: object) -> None:
        return None


def test_connect_timeouts_count_as_failures(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "taos.marketdata")
    codec = HyperliquidBboCodec([SYMBOL], "ws://127.0.0.1:9")
    settings = StreamSettings(connect_timeout_s=0.05, backoff=Backoff(0.01, 0.02))
    client = StreamClient(codec, lambda _q: None, name="t", settings=settings, clock=Clock(),
                          connector=lambda _url: _HangingConnect())  # type: ignore[arg-type,return-value]  # fmt: skip
    client.start()
    try:
        assert wait_until(lambda: client.failures >= 3)
        assert client.connections == 0
    finally:
        client.stop()
    timeouts = [r for r in caplog.records if "connect timeout" in r.getMessage()]
    assert timeouts
    assert timeouts[0].levelno == logging.WARNING
    assert not any("idle or max connection age" in r.getMessage() for r in caplog.records)


def test_stop_with_join_timeout_keeps_thread_and_start_does_not_duplicate(
    server: FakeStreamServer,
) -> None:
    clock = Clock()
    release, entered = threading.Event(), threading.Event()

    def busy_sink(_quotes: list[PriceQuote]) -> None:
        entered.set()
        release.wait(5)  # thread stream sibuk: cancel belum bisa diproses

    codec = HyperliquidBboCodec([SYMBOL], server.url)
    client = StreamClient(codec, busy_sink, name="dup", settings=FAST, clock=clock)
    client.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        server.send(0, bbo(T0))
        assert entered.wait(5)
        client.stop(timeout=0.05)  # join habis waktu: referensi thread tetap disimpan
        assert client.running
        client.start()  # tidak boleh membuat thread kedua selama yang lama hidup
        assert len([t for t in threading.enumerate() if t.name == "taos-stream-dup"]) == 1
    finally:
        release.set()
        client.stop()
    assert stream_threads() == []


def test_stop_before_loop_runs_still_stops() -> None:
    clock = Clock()
    codec = HyperliquidBboCodec([SYMBOL], "ws://127.0.0.1:9")
    client = StreamClient(codec, lambda _q: None, name="early", settings=FAST, clock=clock)
    client.stop()  # stop sebelum start: tidak error
    client._stopping.set()  # pyright: ignore[reportPrivateUsage] - stop "sebelum task ada"
    client._thread_main()  # pyright: ignore[reportPrivateUsage] - harus langsung kembali
    assert client.connections == 0
    assert client.failures == 0


def _ticker(e_ms: int) -> str:
    data = {"E": e_ms, "s": "BTCUSDT", "b": "10.1", "a": "10.2"}
    return json.dumps({"stream": "btcusdt@ticker", "data": data})


def _book_ticker() -> str:
    data = {"s": "BTCUSDT", "b": "10.3", "a": "10.4"}
    return json.dumps({"stream": "btcusdt@bookTicker", "data": data})


def test_codec_state_is_reset_on_reconnect(server: FakeStreamServer) -> None:
    # Jam bursa dari koneksi lama tidak boleh menstempel bookTicker di koneksi baru.
    received: list[PriceQuote] = []
    codec = BinanceBookTickerCodec(["BTC/USDT"], server.url)
    client = StreamClient(codec, received.extend, name="t", settings=FAST, clock=Clock())
    client.start()
    try:
        assert wait_until(lambda: server.open_count() == 1)
        server.send(0, _ticker(int(T0.timestamp() * 1000)))
        assert wait_until(lambda: len(received) == 1)
        server.kill(0)
        assert wait_until(lambda: server.open_count() == 1 and client.connected)
        server.send(1, _book_ticker())
        server.send(1, "garbage")  # penanda: pesan sebelumnya pasti sudah diproses
        assert wait_until(lambda: client.malformed == 1)
        assert len(received) == 1
    finally:
        client.stop()


def test_max_connection_age_forces_reconnect(server: FakeStreamServer) -> None:
    clock = Clock()
    backoff = Backoff(0.01, 0.05)
    settings = StreamSettings(idle_timeout_s=5, max_connection_age_s=0.2, backoff=backoff)
    feed = make_feed(server, clock, RestSource(clock), settings=settings)
    feed.start()
    try:
        assert wait_until(lambda: len(server.connections) >= 2)
    finally:
        feed.stop()


@pytest.mark.parametrize(
    ("attempt", "jitter", "expected"),
    [(0, 0.0, 0.25), (0, 1.0, 0.5), (3, 1.0, 4.0), (10, 0.0, 15.0), (10_000, 1.0, 30.0)],
)
def test_backoff_is_exponential_capped_and_never_zero(
    attempt: int, jitter: float, expected: float
) -> None:
    assert Backoff(base_s=0.5, cap_s=30).delay(attempt, jitter) == expected
