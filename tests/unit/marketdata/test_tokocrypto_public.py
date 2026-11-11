"""Tokocrypto publik (B50): payload rekaman read-only 2026-11-11 di tests/fixtures/tokocrypto."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from taos.marketdata.source import MarketDataError
from taos.marketdata.tokocrypto_public import (
    TokocryptoPublicSource,
    depth_limit,
    market_symbol,
    rules_symbol,
)

D = Decimal
FIXTURES = Path(__file__).parents[2] / "fixtures" / "tokocrypto"
NOW = datetime(2026, 11, 11, 7, 30, 0, tzinfo=UTC)
DATE = "Wed, 11 Nov 2026 07:30:12 GMT"

Handler = Callable[[httpx.Request], httpx.Response]


def _raw(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _handler(seen: list[httpx.Request] | None = None) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        symbol = request.url.params.get("symbol", "")
        path = request.url.path
        if path == "/open/v1/common/symbols":
            name = {"BTC_IDR": "symbols_btc_idr.json", "GOAT_IDR": "symbols_goat_idr.json"}
            return httpx.Response(200, content=_raw(name[symbol]))
        if symbol != "BTCIDR":
            return httpx.Response(400, content=_raw("invalid_symbol.json"))
        name = {"/api/v3/depth": "depth_btcidr.json", "/api/v3/klines": "klines_btcidr_1h.json"}
        return httpx.Response(200, content=_raw(name[path]), headers={"date": DATE})

    return handler


def _source(handler: Handler) -> TokocryptoPublicSource:
    return TokocryptoPublicSource(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
        sleep=lambda _s: None,
    )


def test_symbol_formats() -> None:
    assert market_symbol("BTC/IDR") == "BTCIDR"
    assert rules_symbol("BTC/IDR") == "BTC_IDR"
    assert depth_limit(1) == 5
    assert depth_limit(20) == 20
    assert depth_limit(21) == 50
    assert depth_limit(9999) == 500


def test_quote_from_top_of_documented_depth() -> None:
    seen: list[httpx.Request] = []
    quote = _source(_handler(seen)).quote("BTC/IDR")

    assert seen[0].url.host == "www.tokocrypto.site"
    assert seen[0].url.params["limit"] == "5"
    depth = json.loads(_raw("depth_btcidr.json"))
    assert quote.bid == D(depth["bids"][0][0])
    assert quote.ask == D(depth["asks"][0][0])
    assert quote.bid < quote.ask
    assert quote.venue == "tokocrypto"
    assert quote.source_ts == datetime(2026, 11, 11, 7, 30, 12, tzinfo=UTC)


def test_order_book_uses_a_valid_limit_and_trims() -> None:
    seen: list[httpx.Request] = []
    book = _source(_handler(seen)).order_book("BTC/IDR", depth=2)

    assert seen[0].url.params["limit"] == "5"
    assert len(book.bids) == len(book.asks) == 2


def test_rules_from_the_open_api_listing() -> None:
    seen: list[httpx.Request] = []
    rules = _source(_handler(seen)).market_rules("BTC/IDR")

    assert seen[0].url.host == "www.tokocrypto.com"
    assert (rules.base, rules.quote) == ("BTC", "IDR")  # IDR, bukan IDRT
    assert rules.tick_size == D(1)
    assert rules.lot_size == D("0.00001")
    assert rules.min_notional == D(20000)
    assert str(rules.min_notional) == "20000"  # bukan 2E+4


def test_next_type_pairs_are_refused_clearly() -> None:
    with pytest.raises(MarketDataError, match="NEXT") as info:
        _source(_handler()).market_rules("GOAT/IDR")
    assert not info.value.transient


def test_unknown_market_symbol_is_a_permanent_error() -> None:
    with pytest.raises(MarketDataError, match="Invalid symbol") as info:
        _source(_handler()).order_book("GOAT/IDR")
    assert not info.value.transient


def test_klines() -> None:
    seen: list[httpx.Request] = []
    candles = _source(_handler(seen)).candles("BTC/IDR", "1h", limit=3)

    assert seen[0].url.params["interval"] == "1h"
    first = json.loads(_raw("klines_btcidr_1h.json"))[0]
    assert candles[0].open_time == datetime.fromtimestamp(first[0] / 1000, tz=UTC)
    assert candles[0].high == D(first[2])
    assert candles[-1].closed is False  # candle 07:00 masih berjalan pada 07:30:12


def test_klines_since_and_cap() -> None:
    seen: list[httpx.Request] = []
    since = datetime(2026, 11, 1, tzinfo=UTC)
    _source(_handler(seen)).candles("BTC/IDR", "1h", since=since, limit=5000)

    assert seen[0].url.params["startTime"] == str(int(since.timestamp() * 1000))
    assert seen[0].url.params["limit"] == "1000"


def test_error_envelope_is_reported() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 2802, "msg": "Trading pair does not exist"})

    with pytest.raises(MarketDataError, match="2802"):
        _source(handler).market_rules("BTC/IDR")
