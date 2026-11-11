"""Review #132 H1: budget laju dua jalur, stempel waktu quote, quote ter-cache tanpa jaringan."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from taos.domain.onchain import Token
from taos.domain.types import Candle, PriceQuote
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings, RateBudgetError
from taos.marketdata.jupiter_budget import (
    FEED_LANE_CALLS,
    ORDER_LANE_CALLS,
    feed_calls_per_window,
    order_calls_per_trade,
)
from tests.unit.marketdata.jupiter_fake import SOL_MINT, USDC_MINT, FakeJupiter

D = Decimal
NOW = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
TOKENS = {"SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"), "USDC": Token("USDC", USDC_MINT, 6)}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Reference:
    venue = "binance"

    def candles(self, *args: object, **kwargs: object) -> list[Candle]:
        return []

    def quote(self, symbol: str) -> PriceQuote:
        return PriceQuote("binance", symbol, D("83.10"), D("83.20"), D("83.15"), NOW, NOW)


def _in_thread(work: Callable[[], object]) -> None:
    """Jalankan di thread lain; gagal (bukan hang) bila tertahan lock lebih dari 2 detik."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(2)
    assert not thread.is_alive(), "blocked by a lock held while sleeping"
    assert errors == []


def _expect_exhausted(lane: object) -> None:
    from taos.marketdata.jupiter_budget import LaneExhaustedError, RateLane  # noqa: PLC0415

    assert isinstance(lane, RateLane)
    with pytest.raises(LaneExhaustedError):
        lane.acquire(blocking=False)


def _source(
    fake: FakeJupiter, clock: Clock, sleep: object = None, **settings: object
) -> JupiterQuoteSource:
    return JupiterQuoteSource(
        TOKENS, Reference(), client=fake.client(), clock=clock,
        sleep=sleep or (lambda _s: None), monotonic=lambda: 0.0,  # type: ignore[arg-type]
        settings=JupiterSettings(**settings),  # type: ignore[arg-type]
    )  # fmt: skip


def test_budget_split_fits_the_free_tier() -> None:
    assert FEED_LANE_CALLS + ORDER_LANE_CALLS == 5
    assert feed_calls_per_window(10, 1) == 2
    assert feed_calls_per_window(5, 1) == 4
    assert order_calls_per_trade(1) == 1
    assert order_calls_per_trade(2) == 3


def test_quote_is_stamped_with_the_older_leg() -> None:
    clock = Clock()
    fake = FakeJupiter()
    inner = fake.handle

    def ticking(request: httpx.Request) -> httpx.Response:
        clock.now += timedelta(seconds=1)  # tiap permintaan memakan 1 detik
        return inner(request)

    fake.handle = ticking  # type: ignore[method-assign]
    quote = _source(fake, clock).quote("SOL/USDC")

    assert quote.source_ts == NOW + timedelta(seconds=1)  # leg beli, bukan leg jual (+2 s)
    assert quote.received_ts == quote.source_ts


def test_order_lane_fails_fast_without_sleeping() -> None:
    sleeps: list[float] = []
    fake = FakeJupiter()
    source = _source(fake, Clock(), sleeps.append)

    for _ in range(ORDER_LANE_CALLS):
        source.swap_quote("USDC", "SOL", D(1), exact_out=True)
    with pytest.raises(RateBudgetError) as caught:
        source.swap_quote("USDC", "SOL", D(1), exact_out=True)

    assert caught.value.transient
    assert sleeps == []
    assert fake.calls() == ORDER_LANE_CALLS


def test_order_lane_does_not_retry_rate_limits() -> None:
    sleeps: list[float] = []
    fake = FakeJupiter(statuses=[429])
    source = _source(fake, Clock(), sleeps.append)

    with pytest.raises(RateBudgetError):
        source.swap_quote("USDC", "SOL", D(1), exact_out=True)
    assert sleeps == []
    assert fake.calls() == 1


def test_feed_lane_waits_outside_locks_while_orders_proceed() -> None:
    clock = Clock()
    fake = FakeJupiter()
    seen: list[str] = []
    source: JupiterQuoteSource

    def sleep(seconds: float) -> None:
        # Selama feed menunggu slot, thread lain (venue di bawah oms.lock) bisa membaca cache
        # dan memakai jalur order.
        _in_thread(lambda: source.cached_quote("SOL/USDC"))
        _in_thread(lambda: source.swap_quote("SOL", "USDC", D(1)))
        seen.append(f"slept {seconds}")

    source = _source(fake, clock, sleep)
    source.quote("SOL/USDC")  # 2 dari 3 slot feed
    clock.now += timedelta(seconds=11)  # quote kedaluwarsa; jendela monotonic tidak bergerak

    source.quote("SOL/USDC")  # butuh 2 slot: menunggu di luar lock

    assert seen == ["slept 10.0"]


def test_feed_keeps_working_when_order_lane_is_exhausted() -> None:
    clock = Clock()
    fake = FakeJupiter()
    source = _source(fake, clock)
    for _ in range(ORDER_LANE_CALLS):
        source.swap_quote("SOL", "USDC", D(1))

    assert source.quote("SOL/USDC").bid > 0


def test_cached_quote_never_touches_the_network() -> None:
    clock = Clock()
    fake = FakeJupiter()
    source = _source(fake, clock, max_quote_age=timedelta(seconds=15))

    assert source.cached_quote("SOL/USDC") is None
    assert fake.calls() == 0
    source.quote("SOL/USDC")
    clock.now += timedelta(seconds=14)
    assert source.cached_quote("SOL/USDC") is not None
    clock.now += timedelta(seconds=2)
    assert source.cached_quote("SOL/USDC") is None
    assert fake.calls() == 2


def test_book_reuses_the_feed_level_without_requests() -> None:
    clock = Clock()
    fake = FakeJupiter()
    source = _source(fake, clock)
    source.quote("SOL/USDC")

    book = source.order_book("SOL/USDC")

    assert fake.calls() == 2
    assert len(book.asks) == 1


def test_book_extra_levels_use_the_order_lane() -> None:
    fake = FakeJupiter()
    source = _source(fake, Clock(), book_multiples=(1, 2, 3))
    source.quote("SOL/USDC")

    with pytest.raises(RateBudgetError):
        source.order_book("SOL/USDC")  # 4 permintaan > 2 slot order: gagal cepat


def test_sol_price_comes_from_the_reference_market() -> None:
    source = _source(FakeJupiter(), Clock())

    assert source.sol_price() == D("83.10")


def test_lane_sleeps_without_holding_its_lock() -> None:
    from taos.marketdata.jupiter_budget import RateLane  # noqa: PLC0415

    seen: list[str] = []
    lane: RateLane

    def sleep(seconds: float) -> None:
        # Thread lain tetap bisa memeriksa jalur selama yang pertama menunggu (tanpa deadlock).
        _in_thread(lambda: _expect_exhausted(lane))
        seen.append(f"{seconds}")

    lane = RateLane(1, 10.0, lambda: 0.0, sleep)
    lane.acquire(blocking=True)
    lane.acquire(blocking=True)

    assert seen == ["10.0"]
