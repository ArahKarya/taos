import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from taos.marketdata.binance_public import BinancePublicSource, to_venue_symbol
from taos.marketdata.source import MarketDataError

D = Decimal
NOW = datetime(2026, 11, 4, 2, 0, 0, tzinfo=UTC)
DATE_HEADER = "Wed, 04 Nov 2026 01:59:58 GMT"

Handler = Callable[[httpx.Request], httpx.Response]


def _source(handler: Handler) -> BinancePublicSource:
    return BinancePublicSource(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
        sleep=lambda _s: None,
    )


def _route(routes: dict[str, object], seen: list[httpx.Request] | None = None) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        body = routes[request.url.path]
        return httpx.Response(200, json=body, headers={"date": DATE_HEADER})

    return handler


def test_symbol_mapping() -> None:
    assert to_venue_symbol("BTC/USDT") == "BTCUSDT"
    with pytest.raises(ValueError, match="BASE/QUOTE"):
        to_venue_symbol("BTCUSDT")


def test_quote_parses_decimals_and_server_time() -> None:
    seen: list[httpx.Request] = []
    body = {"symbol": "BTCUSDT", "bidPrice": "65000.01000000", "bidQty": "1.5",
            "askPrice": "65000.02000000", "askQty": "2"}  # fmt: skip
    source = _source(_route({"/api/v3/ticker/bookTicker": body}, seen))

    quote = source.quote("BTC/USDT")

    assert seen[0].url.params["symbol"] == "BTCUSDT"
    assert quote.bid == D("65000.01")
    assert quote.ask == D("65000.02")
    assert isinstance(quote.last, Decimal)
    assert quote.source_ts == datetime(2026, 11, 4, 1, 59, 58, tzinfo=UTC)
    assert quote.received_ts == NOW
    assert quote.venue == "binance"


def test_quote_without_date_header_uses_received_time() -> None:
    body = {"bidPrice": "1", "askPrice": "2"}

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    assert _source(handler).quote("X/Y").source_ts == NOW


def test_order_book() -> None:
    body = {"lastUpdateId": 1, "bids": [["100.5", "1"], ["100.4", "2"]],
            "asks": [["100.6", "3"], ["100.7", "4"]]}  # fmt: skip
    book = _source(_route({"/api/v3/depth": body})).order_book("BTC/USDT", depth=5)

    assert book.bids == ((D("100.5"), D(1)), (D("100.4"), D(2)))
    assert book.asks[0] == (D("100.6"), D(3))


def test_candles() -> None:
    row = [1762214400000, "100", "110", "95", "105", "12.5", 1762228799999, "0", 10, "0", "0", "0"]
    seen: list[httpx.Request] = []
    source = _source(_route({"/api/v3/klines": [row]}, seen))

    (candle,) = source.candles("BTC/USDT", "4h", since=datetime(2025, 11, 4, tzinfo=UTC), limit=10)

    assert seen[0].url.params["interval"] == "4h"
    assert seen[0].url.params["limit"] == "10"
    assert "startTime" in seen[0].url.params
    assert candle.open_time == datetime.fromtimestamp(1762214400, tz=UTC)
    assert (candle.open, candle.high, candle.low, candle.close) == (D(100), D(110), D(95), D(105))
    assert candle.volume == D("12.5")
    assert candle.closed is True  # close_time sudah lewat dari NOW


def test_open_candle_is_marked_not_closed() -> None:
    open_time = int(datetime(2026, 11, 4, 0, 0, tzinfo=UTC).timestamp() * 1000)
    row = [open_time, "1", "1", "1", "1", "1", open_time + 4 * 3600 * 1000 - 1]

    (candle,) = _source(_route({"/api/v3/klines": [row]})).candles("X/Y", "4h")

    assert candle.closed is False


def test_unsupported_timeframe() -> None:
    with pytest.raises(ValueError, match="timeframe"):
        _source(_route({})).candles("X/Y", "7m")


def test_market_rules() -> None:
    info = {
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01000000"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.00001000", "minQty": "0.00001000"},
                    {"filterType": "NOTIONAL", "minNotional": "5.00000000"},
                ],
            }
        ]
    }

    rules = _source(_route({"/api/v3/exchangeInfo": info})).market_rules("BTC/USDT")

    assert (rules.base, rules.quote) == ("BTC", "USDT")
    assert rules.tick_size == D("0.01")
    assert rules.lot_size == D("0.00001")
    assert rules.min_qty == D("0.00001")
    assert rules.min_notional == D(5)


def test_market_rules_legacy_min_notional_filter() -> None:
    info = {"symbols": [{"symbol": "XY", "baseAsset": "X", "quoteAsset": "Y", "filters": [
        {"filterType": "PRICE_FILTER", "tickSize": "1"},
        {"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "1"},
        {"filterType": "MIN_NOTIONAL", "minNotional": "10"}]}]}  # fmt: skip

    assert _source(_route({"/api/v3/exchangeInfo": info})).market_rules("X/Y").min_notional == D(10)


def test_numbers_never_become_float() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        # Angka JSON (bukan string) tetap harus dibaca sebagai Decimal.
        return httpx.Response(200, content=json.dumps({"bidPrice": 0.1, "askPrice": 0.2}).encode())

    quote = _source(handler).quote("X/Y")

    assert quote.bid == D("0.1")


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_errors_are_retried_then_raised(status: int) -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(status, json={"code": -1003, "msg": "busy"})

    with pytest.raises(MarketDataError, match=str(status)) as exc_info:
        _source(handler).quote("X/Y")
    assert exc_info.value.transient
    assert len(calls) == 3


def test_client_errors_are_not_retried() -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})

    with pytest.raises(MarketDataError, match="Invalid symbol") as exc_info:
        _source(handler).quote("NOPE/USDT")
    assert not exc_info.value.transient
    assert len(calls) == 1


def test_network_error_is_transient() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(MarketDataError) as exc_info:
        _source(handler).quote("X/Y")
    assert exc_info.value.transient


def test_malformed_body() -> None:
    with pytest.raises(MarketDataError, match="malformed"):
        _source(_route({"/api/v3/ticker/bookTicker": {"bidPrice": "abc"}})).quote("X/Y")


def test_base_url_override() -> None:
    seen: list[httpx.Request] = []
    source = BinancePublicSource(
        base_url="https://testnet.binance.vision/",
        client=httpx.Client(transport=httpx.MockTransport(_route(
            {"/api/v3/ticker/bookTicker": {"bidPrice": "1", "askPrice": "2"}}, seen))),
        clock=lambda: NOW,
    )  # fmt: skip

    source.quote("X/Y")

    assert seen[0].url.host == "testnet.binance.vision"
