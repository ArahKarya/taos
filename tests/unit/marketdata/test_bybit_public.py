from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from taos.domain.rounding import floor_to_step, round_price
from taos.marketdata.bybit_public import BybitPublicSource, to_venue_symbol
from taos.marketdata.public_rest import RateLimiter
from taos.marketdata.source import MarketDataError
from tests.unit.marketdata.cex_payloads import (
    BYBIT_BOOK,
    BYBIT_INSTRUMENT,
    BYBIT_TICKER,
    Handler,
    bybit_error,
    bybit_kline,
    copy,
)

D = Decimal
NOW = datetime(2026, 11, 11, 8, 30, tzinfo=UTC)
HOUR_MS = 3_600_000


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _source(handler: Handler, sleeps: list[float] | None = None) -> BybitPublicSource:
    def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return BybitPublicSource(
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


def _sequence(responses: list[httpx.Response], seen: list[httpx.Request]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses[min(len(seen) - 1, len(responses) - 1)]

    return handler


def test_symbol_mapping() -> None:
    assert to_venue_symbol("BTC/USDT") == "BTCUSDT"
    with pytest.raises(ValueError, match="BASE/QUOTE"):
        to_venue_symbol("BTCUSDT")


def test_quote_parses_spot_ticker_as_decimal() -> None:
    seen: list[httpx.Request] = []
    quote = _source(_fixed(BYBIT_TICKER, seen)).quote("BTC/USDT")

    assert seen[0].url.path == "/v5/market/tickers"
    assert dict(seen[0].url.params) == {"category": "spot", "symbol": "BTCUSDT"}
    assert (quote.bid, quote.ask) == (D("20517.96"), D("20527.77"))
    assert isinstance(quote.last, Decimal)
    assert quote.venue == "bybit"
    assert quote.source_ts == datetime(2026, 11, 11, 8, 0, 0, 123000, tzinfo=UTC)
    assert quote.received_ts == NOW


def test_order_book_levels_depth_and_limit_cap() -> None:
    seen: list[httpx.Request] = []
    book = _source(_fixed(BYBIT_BOOK, seen)).order_book("BTC/USDT", depth=1)

    assert book.bids == ((D("65485.47"), D("47.081829")),)
    assert book.asks == ((D("65557.7"), D("16.606555")),)
    assert book.source_ts == datetime.fromtimestamp(1716863719.031, tz=UTC)
    _source(_fixed(BYBIT_BOOK, seen)).order_book("BTC/USDT", depth=5000)
    assert seen[-1].url.params["limit"] == "200"


def test_candles_sorted_oldest_first_and_running_candle_not_closed() -> None:
    current = _ms(datetime(2026, 11, 11, 8, tzinfo=UTC))  # 08:00-09:00 masih berjalan
    rows = [[str(current - i * HOUR_MS), "100", "110", "90", str(100 + i), "1.5", "150"]
            for i in range(3)]  # fmt: skip
    seen: list[httpx.Request] = []

    candles = _source(_fixed(bybit_kline(rows), seen)).candles("BTC/USDT", "1h", limit=3)

    assert seen[0].url.params["interval"] == "60"
    assert "start" not in seen[0].url.params
    assert [c.open_time.hour for c in candles] == [6, 7, 8]
    assert [c.closed for c in candles] == [True, True, False]
    assert candles[0].close == D(102)
    assert isinstance(candles[0].volume, Decimal)


def test_candle_closes_exactly_at_open_plus_timeframe() -> None:
    opened = _ms(NOW - timedelta(minutes=15))
    rows = [[str(opened), "1", "1", "1", "1", "1", "1"]]
    (candle,) = _source(_fixed(bybit_kline(rows))).candles("BTC/USDT", "15m", limit=1)
    assert candle.closed


def test_since_requests_a_window_of_limit_candles() -> None:
    since = datetime(2026, 1, 1, tzinfo=UTC)
    seen: list[httpx.Request] = []

    _source(_fixed(bybit_kline([]), seen)).candles("BTC/USDT", "1d", since=since, limit=5000)

    params = seen[0].url.params
    assert params["interval"] == "D"
    assert params["limit"] == "1000"  # batas Bybit per permintaan
    assert params["start"] == str(_ms(since))
    assert params["end"] == str(_ms(since + timedelta(days=1000)) - 1)


def test_unsupported_timeframe_rejected_before_network() -> None:
    with pytest.raises(ValueError, match="unsupported timeframe"):
        _source(_fixed(bybit_kline([]))).candles("BTC/USDT", "3m")


def test_market_rules_from_instrument_info() -> None:
    rules = _source(_fixed(BYBIT_INSTRUMENT)).market_rules("BTC/USDT")

    assert (rules.base, rules.quote) == ("BTC", "USDT")
    assert rules.tick_size == D("0.1")
    assert rules.lot_size == D("0.000001")
    assert rules.min_qty == D("0.000011")
    assert rules.min_notional == D(5)
    # Pembulatan order memakai aturan ini apa adanya (Decimal, tanpa float).
    assert floor_to_step(D("0.0123456789"), rules.lot_size) == D("0.012345")
    assert round_price(D("65000.07"), rules.tick_size, side="buy") == D("65000.0")
    assert round_price(D("65000.07"), rules.tick_size, side="sell") == D("65000.1")


def test_market_rules_without_deprecated_min_qty_falls_back_to_lot() -> None:
    body = copy(BYBIT_INSTRUMENT)
    del body["result"]["list"][0]["lotSizeFilter"]["minOrderQty"]
    assert _source(_fixed(body)).market_rules("BTC/USDT").min_qty == D("0.000001")


def test_unknown_symbol_is_not_transient() -> None:
    body = copy(BYBIT_INSTRUMENT)
    body["result"]["list"] = []
    with pytest.raises(MarketDataError, match="unknown Bybit spot symbol") as info:
        _source(_fixed(body)).market_rules("NOPE/USDT")
    assert not info.value.transient


def test_error_code_is_not_retried() -> None:
    seen: list[httpx.Request] = []
    handler = _fixed(bybit_error(10001, "Not supported symbols"), seen)
    with pytest.raises(MarketDataError, match="Bybit error 10001") as info:
        _source(handler).quote("BTC/USDT")
    assert not info.value.transient
    assert len(seen) == 1


def test_rate_limit_code_in_body_is_retried() -> None:
    seen: list[httpx.Request] = []
    responses = [httpx.Response(200, json=bybit_error(10006, "Too many visits!")),
                 httpx.Response(200, json=BYBIT_TICKER)]  # fmt: skip
    assert _source(_sequence(responses, seen)).quote("BTC/USDT").bid == D("20517.96")
    assert len(seen) == 2


def test_http_429_and_5xx_retry_with_backoff_then_give_up() -> None:
    seen: list[httpx.Request] = []
    sleeps: list[float] = []
    responses = [httpx.Response(429, headers={"retry-after": "2"}), httpx.Response(502)]
    with pytest.raises(MarketDataError, match="Bybit returned 502") as info:
        _source(_sequence(responses, seen), sleeps).quote("BTC/USDT")
    assert info.value.transient
    assert len(seen) == 3
    assert sleeps == [2.0, 1.0]  # Retry-After dihormati, lalu backoff eksponensial


def test_403_is_a_clear_non_transient_network_error() -> None:
    seen: list[httpx.Request] = []
    handler = _fixed({"retCode": 0}, seen)

    def forbidden(request: httpx.Request) -> httpx.Response:
        handler(request)
        return httpx.Response(403, text="<html>CloudFront</html>")

    with pytest.raises(MarketDataError, match="region block or IP rate-limit ban") as info:
        _source(forbidden).quote("BTC/USDT")
    assert not info.value.transient
    assert "B19" in str(info.value)
    assert len(seen) == 1


def test_network_error_is_transient() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns", request=request)

    with pytest.raises(MarketDataError, match="network error") as info:
        _source(broken).quote("BTC/USDT")
    assert info.value.transient


def test_malformed_payload_is_not_transient() -> None:
    body = copy(BYBIT_TICKER)
    body["result"]["list"][0]["bid1Price"] = ""
    with pytest.raises(MarketDataError, match="malformed response from Bybit"):
        _source(_fixed(body)).quote("BTC/USDT")
