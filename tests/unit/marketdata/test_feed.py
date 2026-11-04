import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.domain.types import PriceQuote
from taos.marketdata.feed import PriceFeed, StaticFeed
from taos.marketdata.source import MarketDataError

D = Decimal
T0 = datetime(2026, 11, 4, tzinfo=UTC)


class FakeSource:
    def __init__(self) -> None:
        self.calls = 0
        self.fail = False
        self.now = T0

    def quote(self, symbol: str) -> PriceQuote:
        self.calls += 1
        if self.fail:
            raise MarketDataError("down", transient=True)
        return PriceQuote("binance", symbol, D(100), D(101), D(100), self.now, self.now)


def test_poll_once_updates_latest() -> None:
    source = FakeSource()
    feed = PriceFeed(source, ["BTC/USDT"], clock=lambda: source.now)

    feed.poll_once()

    quote = feed.latest("BTC/USDT")
    assert quote is not None
    assert quote.bid == D(100)
    assert feed.latest("ETH/USDT") is None


def test_staleness_from_source_timestamp() -> None:
    source = FakeSource()
    now = [T0]
    feed = PriceFeed(source, ["BTC/USDT"], clock=lambda: now[0])
    feed.poll_once()

    assert not feed.is_stale("BTC/USDT", timedelta(seconds=10))
    now[0] = T0 + timedelta(seconds=11)
    assert feed.is_stale("BTC/USDT", timedelta(seconds=10))
    assert feed.is_stale("ETH/USDT", timedelta(seconds=10))  # tidak ada data = basi


def test_failed_poll_keeps_last_quote_which_ages(caplog: object) -> None:
    source = FakeSource()
    now = [T0]
    feed = PriceFeed(
        source, ["BTC/USDT"], clock=lambda: now[0], stale_alert_after=timedelta(seconds=60)
    )
    feed.poll_once()
    source.fail = True
    now[0] = T0 + timedelta(seconds=90)

    feed.poll_once()

    assert feed.latest("BTC/USDT") is not None
    assert feed.is_stale("BTC/USDT", timedelta(seconds=10))
    assert feed.stale_symbols() == ("BTC/USDT",)


def test_background_thread_polls_and_stops() -> None:
    source = FakeSource()
    polled = threading.Event()

    class Notifying(FakeSource):
        def quote(self, symbol: str) -> PriceQuote:
            polled.set()
            return super().quote(symbol)

    feed = PriceFeed(Notifying(), ["BTC/USDT"], poll_interval_s=0.01)
    feed.start()
    try:
        assert polled.wait(2)
    finally:
        feed.stop()
    assert not feed.running
    del source


def test_static_feed_can_freeze() -> None:
    quote = PriceQuote("paper", "BTC/USDT", D(1), D(2), D(1), T0, T0)
    now = [T0]
    feed = StaticFeed({"BTC/USDT": quote}, clock=lambda: now[0])

    assert feed.latest("BTC/USDT") == quote
    now[0] = T0 + timedelta(minutes=5)
    assert feed.is_stale("BTC/USDT", timedelta(seconds=10))

    feed.set(PriceQuote("paper", "BTC/USDT", D(3), D(4), D(3), now[0], now[0]))
    assert not feed.is_stale("BTC/USDT", timedelta(seconds=10))
