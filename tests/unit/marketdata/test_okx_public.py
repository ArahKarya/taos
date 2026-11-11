from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from taos.domain.rounding import floor_to_step
from taos.marketdata.okx_public import OkxPublicSource, to_venue_symbol
from taos.marketdata.public_rest import RateLimiter
from taos.marketdata.source import MarketDataError
from tests.unit.marketdata.cex_payloads import (
    OKX_BOOK,
    OKX_INSTRUMENT,
    OKX_TICKER,
    Handler,
    okx_error,
    okx_row,
    okx_rows,
)

D = Decimal
NOW = datetime(2026, 11, 11, 8, 30, tzinfo=UTC)
HOUR = timedelta(hours=1)
HOUR_MS = 3_600_000


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _source(handler: Handler, sleeps: list[float] | None = None) -> OkxPublicSource:
    def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return OkxPublicSource(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
        sleep=sleep,
        limiter=RateLimiter(0, sleep=sleep),
    )


def _fixed(body: dict[str, Any], seen: list[httpx.Request] | None = None) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=body)

    return handler


class FakeOkxCandles:
    """Server candle OKX tiruan (1h): terbaru dulu, pagination after/before."""

    def __init__(self, first: datetime, last: datetime) -> None:
        self.seen: list[httpx.Request] = []
        count = int((last - first) / HOUR) + 1
        self.times = [_ms(first) + i * HOUR_MS for i in range(count)]
        self.running = _ms(last) if last + HOUR > NOW else None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        params = request.url.params
        recent = request.url.path.endswith("/market/candles")
        cap = 300 if recent else 100
        limit = min(int(params.get("limit", "100")), cap)
        after = int(params.get("after", str(2**62)))
        before = int(params.get("before", "-1"))
        picked = [t for t in reversed(self.times) if before < t < after][:limit]
        rows = [okx_row(t, str(t // HOUR_MS % 1000),
                        confirm="0" if t == self.running else "1") for t in picked]  # fmt: skip
        return httpx.Response(200, json=okx_rows(rows))


def test_symbol_mapping() -> None:
    assert to_venue_symbol("eth/usdt") == "ETH-USDT"
    with pytest.raises(ValueError, match="BASE/QUOTE"):
        to_venue_symbol("BTC/USDC:USDC")


def test_quote_parses_ticker() -> None:
    seen: list[httpx.Request] = []
    quote = _source(_fixed(OKX_TICKER, seen)).quote("BTC/USDT")

    assert seen[0].url.path == "/api/v5/market/ticker"
    assert seen[0].url.params["instId"] == "BTC-USDT"
    assert (quote.bid, quote.ask) == (D("8888.88"), D("9999.99"))
    assert quote.venue == "okx"
    assert quote.source_ts == datetime.fromtimestamp(1597026383.085, tz=UTC)


def test_order_book_ignores_extra_level_fields() -> None:
    seen: list[httpx.Request] = []
    book = _source(_fixed(OKX_BOOK, seen)).order_book("BTC/USDT", depth=1)

    assert seen[0].url.params["sz"] == "1"
    assert book.asks == ((D("41006.8"), D("0.60038921")),)
    assert book.bids == ((D("41006.3"), D("0.30178218")),)


def test_closed_flag_comes_from_confirm_field() -> None:
    current = _ms(datetime(2026, 11, 11, 8, tzinfo=UTC))
    rows = [okx_row(current, "3", confirm="0"), okx_row(current - HOUR_MS, "2"),
            okx_row(current - 2 * HOUR_MS, "1")]  # fmt: skip
    seen: list[httpx.Request] = []

    candles = _source(_fixed(okx_rows(rows), seen)).candles("BTC/USDT", "1h", limit=3)

    assert seen[0].url.path == "/api/v5/market/candles"
    assert seen[0].url.params["bar"] == "1H"
    assert [c.close for c in candles] == [D(1), D(2), D(3)]
    assert [c.closed for c in candles] == [True, True, False]


def test_old_candle_still_marked_running_by_venue_is_not_closed() -> None:
    # Jam lokal bilang sudah lewat, tetapi bursa belum mengonfirmasi: percayai bursa.
    rows = [okx_row(_ms(NOW - 3 * HOUR), "1", confirm="0")]
    (candle,) = _source(_fixed(okx_rows(rows))).candles("BTC/USDT", "1h", limit=1)
    assert not candle.closed


def test_daily_bar_is_utc_aligned() -> None:
    seen: list[httpx.Request] = []
    _source(_fixed(okx_rows([]), seen)).candles("BTC/USDT", "1d", limit=2)
    assert seen[0].url.params["bar"] == "1Dutc"


def test_latest_pages_back_through_history_candles() -> None:
    server = FakeOkxCandles(NOW.replace(minute=0) - 400 * HOUR, NOW.replace(minute=0))

    candles = _source(server).candles("BTC/USDT", "1h", limit=350)

    paths = [r.url.path for r in server.seen]
    assert paths == ["/api/v5/market/candles", "/api/v5/market/history-candles"]
    assert server.seen[1].url.params["limit"] == "50"
    assert len(candles) == 350
    opens = [c.open_time for c in candles]
    assert opens == sorted(opens)
    assert len(set(opens)) == 350
    assert opens[-1] == NOW.replace(minute=0)
    assert not candles[-1].closed
    assert all(c.closed for c in candles[:-1])


def test_since_walks_forward_in_windows_of_100() -> None:
    first = NOW.replace(minute=0) - 250 * HOUR
    server = FakeOkxCandles(first, NOW.replace(minute=0))
    since = first + 10 * HOUR

    candles = _source(server).candles("BTC/USDT", "1h", since=since, limit=230)

    assert {r.url.path for r in server.seen} == {"/api/v5/market/history-candles"}
    assert server.seen[0].url.params["before"] == str(_ms(since) - 1)
    assert server.seen[0].url.params["after"] == str(_ms(since + 100 * HOUR))
    assert len(server.seen) == 3
    assert [c.open_time for c in candles] == [since + i * HOUR for i in range(230)]


def test_since_before_listing_skips_empty_windows() -> None:
    first = NOW.replace(minute=0) - 50 * HOUR
    server = FakeOkxCandles(first, NOW.replace(minute=0))

    candles = _source(server).candles("BTC/USDT", "1h", since=first - 300 * HOUR, limit=1000)

    assert candles[0].open_time == first
    assert len(candles) == 51


def test_market_rules_from_instruments() -> None:
    seen: list[httpx.Request] = []
    rules = _source(_fixed(OKX_INSTRUMENT, seen)).market_rules("BTC/USDT")

    assert dict(seen[0].url.params) == {"instType": "SPOT", "instId": "BTC-USDT"}
    assert (rules.base, rules.quote) == ("BTC", "USDT")
    assert rules.tick_size == D("0.1")
    assert rules.lot_size == D("0.00000001")
    assert rules.min_qty == D("0.00001")
    assert rules.min_notional == D(0)  # OKX tidak menerbitkan notional minimum spot
    assert floor_to_step(D("0.123456789"), rules.lot_size) == D("0.12345678")


def test_unknown_instrument_error_code() -> None:
    handler = _fixed(okx_error("51001", "Instrument ID does not exist"))
    with pytest.raises(MarketDataError, match="OKX error 51001") as info:
        _source(handler).market_rules("NOPE/USDT")
    assert not info.value.transient


def test_rate_limited_429_is_retried() -> None:
    seen: list[httpx.Request] = []
    sleeps: list[float] = []
    responses = [httpx.Response(429, json=okx_error("50011", "Too Many Requests")),
                 httpx.Response(200, json=OKX_TICKER)]  # fmt: skip

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses[len(seen) - 1]

    assert _source(handler, sleeps).quote("BTC/USDT").ask == D("9999.99")
    assert sleeps == [0.5]


def test_rate_limit_code_with_http_200_is_retried() -> None:
    seen: list[httpx.Request] = []
    responses = [okx_error("50011", "Too Many Requests"), OKX_TICKER]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=responses[len(seen) - 1])

    assert _source(handler).quote("BTC/USDT").bid == D("8888.88")


def test_451_is_a_clear_non_transient_network_error() -> None:
    def blocked(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(451)

    with pytest.raises(MarketDataError, match="OKX returned 451: access denied") as info:
        _source(blocked).quote("BTC/USDT")
    assert not info.value.transient
