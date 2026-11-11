"""F7-1: sumber data Jupiter (quote nyata -> bid/ask, book sintetis, aturan, retry, cache)."""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal

import httpx
import pytest

from taos.domain.onchain import Token
from taos.domain.types import Candle, MarketRules, OrderBook, PriceQuote
from taos.llm.retry import RetryPolicy
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings, UnknownSymbolError
from taos.marketdata.source import MarketDataError
from tests.unit.marketdata.jupiter_fake import LIVE_SOL_TO_USDC, SOL_MINT, USDC_MINT, FakeJupiter

D = Decimal
NOW = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
TOKENS = {
    "SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"),
    "USDC": Token("USDC", USDC_MINT, 6),
}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Reference:
    """Sumber candle acuan (Binance) palsu."""

    venue = "binance"

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, datetime | None, int]] = []

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        self.asked.append((symbol, timeframe, since, limit))
        return [Candle("binance", symbol, timeframe, NOW, D(80), D(85), D(79), D(83), D(10))]

    def quote(self, symbol: str) -> PriceQuote:
        raise AssertionError("reference quotes must not be used")

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        raise AssertionError("reference books must not be used")

    def market_rules(self, symbol: str) -> MarketRules:
        raise AssertionError("reference rules must not be used")


def _source(
    fake: FakeJupiter, clock: Clock | None = None, **settings: object
) -> tuple[JupiterQuoteSource, list[float]]:
    sleeps: list[float] = []
    source = JupiterQuoteSource(
        TOKENS,
        Reference(),
        settings=JupiterSettings(**settings),  # type: ignore[arg-type]
        client=fake.client(),
        clock=clock or Clock(),
        sleep=sleeps.append,
        monotonic=lambda: 0.0,
        retry=RetryPolicy(max_attempts=3, base_delay=1, max_delay=10),
    )
    return source, sleeps


def test_quote_bid_ask_from_sell_and_buy_quotes_of_reference_size() -> None:
    fake = FakeJupiter(price=D("83.30"), impact_per_quote=D(0))
    source, _ = _source(fake)

    quote = source.quote("SOL/USDC")

    buy, sell = (r.url.params for r in fake.requests)
    assert (buy["inputMint"], buy["outputMint"], buy["amount"]) == (USDC_MINT, SOL_MINT,
                                                                    "100000000")  # fmt: skip
    assert (sell["inputMint"], sell["amount"]) == (SOL_MINT, "1200480192")  # 100/83.30 floored
    assert buy["swapMode"] == "ExactIn"
    assert buy["slippageBps"] == "50"
    assert isinstance(quote.bid, Decimal)
    assert quote.bid <= quote.ask
    assert abs(quote.ask - D("83.30")) < D("0.0001")
    assert quote.source_ts == NOW
    assert quote.venue == "jupiter"


def test_impact_widens_the_spread_and_book_is_monotonic() -> None:
    fake = FakeJupiter(impact_per_quote=D("0.00001"))
    source, _ = _source(fake, book_multiples=(1, 10))

    book = source.order_book("SOL/USDC")

    assert len(book.asks) == len(book.bids) == 2
    assert book.asks[0][0] < book.asks[1][0]
    assert book.bids[0][0] > book.bids[1][0]
    expected = (D(1000) * D("0.99") / D("83.30")).quantize(D("1e-9"), rounding=ROUND_FLOOR)
    assert sum(q for _, q in book.asks) == expected  # SOL dari quote 10 x 100 USDC
    assert fake.calls() == 4


def test_quotes_are_cached_within_ttl_to_respect_rate_limit() -> None:
    fake = FakeJupiter()
    clock = Clock()
    source, _ = _source(fake, clock, quote_ttl=timedelta(seconds=5))

    source.quote("SOL/USDC")
    source.order_book("SOL/USDC")  # level 1 dipakai ulang: hanya level 10x yang diambil
    source.quote("SOL/USDC")
    assert fake.calls() == 4

    clock.now += timedelta(seconds=6)
    refreshed = source.quote("SOL/USDC")
    assert fake.calls() == 6
    assert refreshed.source_ts == clock.now


def test_market_rules_from_registry() -> None:
    source, _ = _source(FakeJupiter(), min_notional=D(2))

    rules = source.market_rules("SOL/USDC")

    assert (rules.base, rules.quote) == ("SOL", "USDC")
    assert rules.lot_size == rules.min_qty == D("0.000000001")
    assert rules.tick_size == D("0.000001")
    assert rules.min_notional == D(2)


def test_unknown_token_is_rejected_without_a_request() -> None:
    fake = FakeJupiter()
    source, _ = _source(fake)

    with pytest.raises(UnknownSymbolError):
        source.quote("BONK/USDC")
    with pytest.raises(LookupError):
        source.market_rules("SOL/USDT")
    assert fake.calls() == 0


def test_candles_come_from_reference_symbol_relabelled() -> None:
    source, _ = _source(FakeJupiter())
    reference = source.reference

    candles = source.candles("SOL/USDC", "1h", limit=3)

    assert reference.asked == [("SOL/USDT", "1h", None, 3)]  # type: ignore[attr-defined]
    assert (candles[0].venue, candles[0].symbol) == ("jupiter", "SOL/USDC")
    assert candles[0].close == D(83)


def test_rate_limit_is_retried_with_backoff() -> None:
    fake = FakeJupiter(statuses=[429, 503])
    source, sleeps = _source(fake)

    source.quote("SOL/USDC")

    assert sleeps[:2] == [1, 2]


def test_persistent_rate_limit_is_transient_error() -> None:
    source, _ = _source(FakeJupiter(statuses=[429, 429, 429]))

    with pytest.raises(MarketDataError) as caught:
        source.quote("SOL/USDC")
    assert caught.value.transient


def test_route_error_is_not_transient() -> None:
    fake = FakeJupiter(statuses=[400])
    source, sleeps = _source(fake)

    with pytest.raises(MarketDataError) as caught:
        source.quote("SOL/USDC")
    assert not caught.value.transient
    assert sleeps == []


def test_network_error_is_transient() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout", request=request)

    source = JupiterQuoteSource(TOKENS, Reference(), client=httpx.Client(
        transport=httpx.MockTransport(boom)), sleep=lambda _s: None)  # fmt: skip

    with pytest.raises(MarketDataError) as caught:
        source.quote("SOL/USDC")
    assert caught.value.transient


def test_malformed_payload_is_rejected() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**LIVE_SOL_TO_USDC, "outAmount": "12.5"})

    source = JupiterQuoteSource(TOKENS, Reference(), client=httpx.Client(
        transport=httpx.MockTransport(broken)), sleep=lambda _s: None)  # fmt: skip

    with pytest.raises(MarketDataError, match="malformed"):
        source.quote("SOL/USDC")


def test_swap_quote_exact_out_and_impact_fraction() -> None:
    fake = FakeJupiter(price=D(100), impact_per_quote=D("0.0001"))
    source, _ = _source(fake)

    quote = source.swap_quote("USDC", "SOL", D("2"), exact_out=True)

    assert quote.out_amount == D(2)
    assert quote.in_amount == D(204)  # 200 x (1 + 0.02)
    assert quote.price_impact_pct == D("2.00")  # pecahan Jupiter x 100
    assert fake.requests[-1].url.params["swapMode"] == "ExactOut"


def test_rate_limiter_spaces_requests_within_window() -> None:
    fake = FakeJupiter()
    sleeps: list[float] = []
    ticks = iter(float(i) / 10 for i in range(100))
    source = JupiterQuoteSource(TOKENS, Reference(), client=fake.client(), sleep=sleeps.append,
                                monotonic=lambda: next(ticks), settings=JupiterSettings(
                                    book_multiples=(1, 2, 3)))  # fmt: skip

    source.order_book("SOL/USDC")  # 6 permintaan > 5 per jendela 10 detik

    assert len(sleeps) == 1
    assert 9 < sleeps[0] <= 10
