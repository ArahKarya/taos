"""Indodax publik (B50): payload rekaman read-only 2026-11-11 di tests/fixtures/indodax."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from taos.domain.rounding import floor_to_step, round_price
from taos.marketdata.indodax_public import IndodaxPublicSource, pair_id, ticker_id
from taos.marketdata.source import MarketDataError

D = Decimal
FIXTURES = Path(__file__).parents[2] / "fixtures" / "indodax"
NOW = datetime(2026, 11, 11, 7, 30, 0, tzinfo=UTC)

Handler = Callable[[httpx.Request], httpx.Response]


def _raw(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


ROUTES = {
    "/api/ticker/btcidr": "ticker_btcidr.json",
    "/api/ticker/pepeidr": "ticker_pepeidr.json",
    "/api/depth/btcidr": "depth_btcidr.json",
    "/api/pairs": "pairs.json",
    "/api/price_increments": "price_increments.json",
    "/api/ticker/nopeidr": "invalid_pair.json",
}


def _handler(
    seen: list[httpx.Request] | None = None, headers: dict[str, str] | None = None
) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        path = request.url.path
        if path == "/tradingview/history_v2":
            name = f"history_{request.url.params['symbol'].lower()}_{request.url.params['tf']}"
            return httpx.Response(200, content=_raw(f"{name}.json"))
        return httpx.Response(200, content=_raw(ROUTES[path]), headers=headers or {})

    return handler


def _source(handler: Handler, clock: datetime = NOW) -> IndodaxPublicSource:
    return IndodaxPublicSource(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: clock,
        sleep=lambda _s: None,
    )


def test_symbol_mapping() -> None:
    assert pair_id("BTC/IDR") == "btcidr"
    assert ticker_id("PEPE/IDR") == "pepe_idr"
    with pytest.raises(ValueError, match="BASE/QUOTE"):
        pair_id("btc_idr")


def test_quote_uses_server_time_not_response_time() -> None:
    seen: list[httpx.Request] = []
    quote = _source(_handler(seen)).quote("BTC/IDR")

    assert seen[0].url.path == "/api/ticker/btcidr"
    assert quote.bid == D(1335057000)
    assert quote.ask == D(1336482000)
    assert quote.last == D(1335769500)
    assert quote.venue == "indodax"
    # Data dari cache CDN: waktu sumber = server_time ticker, bukan saat respons diterima.
    assert quote.source_ts == datetime.fromtimestamp(1794382040, tz=UTC)
    assert quote.received_ts == NOW


def test_quote_keeps_tiny_idr_prices_exact() -> None:
    quote = _source(_handler()).quote("PEPE/IDR")

    assert quote.bid == D("0.095952")
    assert quote.ask == D("0.096068")


def test_order_book_levels_and_cdn_last_modified() -> None:
    handler = _handler(headers={"last-modified": "Wed, 11 Nov 2026 07:27:25 GMT"})
    book = _source(handler).order_book("BTC/IDR", depth=3)

    assert book.bids[0] == (D(1335059000), D("0.33763659"))
    assert len(book.bids) == len(book.asks) == 3
    assert book.best_bid is not None
    assert book.best_ask is not None
    assert book.best_bid < book.best_ask
    assert book.source_ts == datetime(2026, 11, 11, 7, 27, 25, tzinfo=UTC)


def test_order_book_falls_back_to_date_minus_age() -> None:
    handler = _handler(headers={"date": "Wed, 11 Nov 2026 07:28:34 GMT", "age": "4"})
    book = _source(handler).order_book("BTC/IDR")

    assert book.source_ts == datetime(2026, 11, 11, 7, 28, 30, tzinfo=UTC)


def test_rules_from_pairs_and_increments_are_plain_idr_integers() -> None:
    rules = _source(_handler()).market_rules("BTC/IDR")

    assert (rules.base, rules.quote) == ("BTC", "IDR")
    assert rules.tick_size == D(1000)
    assert rules.lot_size == D("0.00000001")
    assert rules.min_qty == D("0.00000748")
    assert rules.min_notional == D(10000)
    # Tanpa eksponen: `1E+3` akan tampil sebagai `1.335059E+9` setelah pembulatan.
    assert str(rules.tick_size) == "1000"
    assert str(rules.min_notional) == "10000"


def test_rounding_to_an_idr_tick_stays_exact_and_readable() -> None:
    rules = _source(_handler()).market_rules("BTC/IDR")
    price = round_price(D("1335059999.99"), rules.tick_size, side="buy")

    assert price == D(1335059000)
    assert str(price) == "1335059000"
    assert floor_to_step(D("0.123456789"), rules.lot_size) == D("0.12345678")


def test_rules_for_a_meme_coin() -> None:
    rules = _source(_handler()).market_rules("PEPE/IDR")

    assert rules.tick_size == D("0.000001")
    assert rules.lot_size == D(1)
    assert rules.min_qty == D("104218.77605469")


def test_metadata_is_cached() -> None:
    seen: list[httpx.Request] = []
    source = _source(_handler(seen))
    source.market_rules("BTC/IDR")
    source.market_rules("ETH/IDR")

    assert [r.url.path for r in seen] == ["/api/pairs", "/api/price_increments"]


def test_unknown_pair_is_refused() -> None:
    with pytest.raises(MarketDataError, match="unknown Indodax pair") as info:
        _source(_handler()).market_rules("NOPE/IDR")
    assert not info.value.transient


def test_error_inside_http_200_is_refused() -> None:
    with pytest.raises(MarketDataError, match="Invalid Pair") as info:
        _source(_handler()).quote("NOPE/IDR")
    assert not info.value.transient


def test_candles_from_history_endpoint() -> None:
    seen: list[httpx.Request] = []
    candles = _source(_handler(seen)).candles("BTC/IDR", "1h", limit=4)

    params = seen[0].url.params
    assert (params["symbol"], params["tf"]) == ("BTCIDR", "60")
    assert int(params["to"]) - int(params["from"]) == 4 * 3600
    rows = json.loads(_raw("history_btcidr_60.json"))[-4:]  # tanpa since: yang terbaru
    assert len(candles) == 4
    assert candles[0].open_time == datetime.fromtimestamp(rows[0]["Time"], tz=UTC)
    assert candles[0].open == D(rows[0]["Open"])
    assert candles[0].volume == D(rows[0]["Volume"])
    assert all(isinstance(c.close, Decimal) for c in candles)
    # Candle terakhir (07:00 UTC) masih berjalan pada 07:30.
    assert candles[-1].closed is False
    assert all(c.closed for c in candles[:-1])


def test_candles_number_prices_never_pass_through_float() -> None:
    candles = _source(_handler()).candles("PEPE/IDR", "15m", limit=3)

    assert candles[0].open == D("0.096211")
    assert str(candles[0].low) == "0.0958"


def test_candles_since_pages_forward() -> None:
    seen: list[httpx.Request] = []
    since = NOW - timedelta(hours=10)
    _source(_handler(seen)).candles("BTC/IDR", "1h", since=since, limit=2)

    params = seen[0].url.params
    assert int(params["from"]) == int(since.timestamp())
    assert int(params["to"]) == int((since + timedelta(hours=2)).timestamp())


def test_unsupported_timeframe_is_refused() -> None:
    with pytest.raises(MarketDataError, match="no 30m"):
        _source(_handler()).candles("BTC/IDR", "30m")


def test_rate_limit_is_retried_then_reported() -> None:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, json={"error": "too_many_requests"})

    with pytest.raises(MarketDataError, match="429") as info:
        _source(handler).quote("BTC/IDR")
    assert info.value.transient
    assert len(calls) == 3
