"""F6-3 (#105): data pasar publik Hyperliquid lewat `info`, tanpa float (B34)."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from taos.marketdata.hyperliquid_public import HyperliquidPublicSource, coin_of
from taos.marketdata.source import MarketDataError

D = Decimal
NOW = datetime(2026, 11, 11, 3, 0, tzinfo=UTC)
META = [
    {"universe": [{"szDecimals": 5, "name": "BTC", "maxLeverage": 40, "marginTableId": 56}]},
    [{"funding": "0.0000125", "markPx": "73416.0", "midPx": "73415.5", "oraclePx": "73445.4"}],
]
BOOK = {
    "coin": "BTC",
    "time": 1794363540319,
    "levels": [
        [{"px": "73415.0", "sz": "0.51375", "n": 7}, {"px": "73414.0", "sz": "1.2", "n": 3}],
        [{"px": "73416.0", "sz": "0.8", "n": 2}],
    ],
}
CANDLES = [
    {"t": 1794355200000, "T": 1794358799999, "s": "BTC", "i": "1h", "o": "73400.0",
     "c": "73510.0", "h": "73600.0", "l": "73300.0", "v": "900.1", "n": 1},
    {"t": 1794358800000, "T": 1794362399999, "s": "BTC", "i": "1h", "o": "73510.0",
     "c": "73568.0", "h": "74000.0", "l": "73323.0", "v": "1261.51434", "n": 14661},
]  # fmt: skip


def _source(
    status: int = 200, calls: list[dict[str, object]] | None = None
) -> HyperliquidPublicSource:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if calls is not None:
            calls.append(payload)
        if status != 200:
            return httpx.Response(status, text="busy")
        kind = payload["type"]
        body = {"metaAndAssetCtxs": META, "l2Book": BOOK, "candleSnapshot": CANDLES}[kind]
        return httpx.Response(200, content=json.dumps(body).encode())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return HyperliquidPublicSource(client=client, clock=lambda: NOW, sleep=lambda _s: None)


def test_symbols_map_to_coins() -> None:
    assert coin_of("BTC/USDC:USDC") == "BTC"
    with pytest.raises(ValueError, match="BASE/USDC"):
        coin_of("BTC/USDT")


def test_market_rules_from_metadata() -> None:
    rules = _source().market_rules("BTC/USDC:USDC")

    assert rules.lot_size == D("0.00001")
    assert rules.tick_size == D("0.1")
    assert rules.min_notional == D(10)
    assert rules.max_leverage == D(40)
    assert rules.maintenance_margin == D(1) / D(80)
    assert rules.quote == "USDC"


def test_order_book_and_quote_are_decimals() -> None:
    source = _source()

    book = source.order_book("BTC/USDC:USDC", depth=1)
    quote = source.quote("BTC/USDC:USDC")

    assert book.bids == ((D("73415.0"), D("0.51375")),)
    assert isinstance(book.asks[0][0], Decimal)
    assert (quote.bid, quote.ask) == (D("73415.0"), D("73416.0"))
    assert quote.source_ts.year == 2026


def test_candles_mark_the_open_one_unclosed() -> None:
    candles = _source().candles("BTC/USDC:USDC", "1h", limit=10)

    assert [c.close for c in candles] == [D("73510.0"), D("73568.0")]
    assert all(c.closed for c in candles)  # keduanya sudah tutup sebelum NOW
    assert isinstance(candles[0].volume, Decimal)


def test_funding_and_mark() -> None:
    source = _source()

    assert source.funding_rate("BTC/USDC:USDC") == D("0.0000125")
    assert source.mark_price("BTC/USDC:USDC") == D("73416.0")


def test_metadata_is_cached_for_rules_but_refreshed_for_funding() -> None:
    calls: list[dict[str, object]] = []
    source = _source(calls=calls)

    source.market_rules("BTC/USDC:USDC")
    source.market_rules("BTC/USDC:USDC")
    source.funding_rate("BTC/USDC:USDC")

    assert [c["type"] for c in calls] == ["metaAndAssetCtxs", "metaAndAssetCtxs"]


def test_unknown_asset_and_errors() -> None:
    with pytest.raises(MarketDataError, match="unknown Hyperliquid asset"):
        _source().market_rules("DOGE/USDC:USDC")
    with pytest.raises(MarketDataError, match="503") as busy:
        _source(status=503).quote("BTC/USDC:USDC")
    assert busy.value.transient
    with pytest.raises(MarketDataError, match="timeframe"):
        _source().candles("BTC/USDC:USDC", "3h")


def test_get_funding_tool_on_perps_and_spot(tmp_path: object) -> None:
    from taos.tools.builtin.market import register_market_tools  # noqa: PLC0415
    from taos.tools.builtin.trading_context import TradingContext  # noqa: PLC0415
    from taos.tools.registry import ToolRegistry  # noqa: PLC0415

    class Perp:
        def funding_rate(self, symbol: str) -> Decimal:
            assert symbol == "BTC/USDC:USDC"
            return D("0.0000125")

    def tool(market: object) -> object:
        registry = ToolRegistry()
        ctx = TradingContext(oms=None, market=market, venue="hl",  # type: ignore[arg-type]
                             symbols=("BTC/USDC:USDC",))  # fmt: skip
        register_market_tools(registry, ctx)
        entry = registry.get("get_funding")
        assert entry is not None
        return entry.handler

    perp = tool(Perp())(symbol="BTC/USDC:USDC")  # type: ignore[operator]
    assert perp["funding_rate_per_hour"] == "0.0000125"  # type: ignore[index]
    with pytest.raises(ValueError, match="perpetual"):
        tool(object())(symbol="BTC/USDC:USDC")  # type: ignore[operator]


def test_candles_since_returns_the_first_rows_for_paging() -> None:
    """#115: backtest meminta halaman sejak `since`; sumber harus memberi candle PERTAMA."""
    since = datetime.fromtimestamp(1794355200, tz=UTC)

    [first] = _source().candles("BTC/USDC:USDC", "1h", since=since, limit=1)

    assert first.open_time == since
