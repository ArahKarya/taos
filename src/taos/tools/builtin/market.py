"""Toolset `market` (read-only): harga, order book ringkas, candle ringkas, indikator."""

from decimal import Decimal
from typing import cast

from taos.domain.types import Candle
from taos.marketdata import indicators as ind
from taos.marketdata.source import TIMEFRAMES
from taos.tools.builtin.market_context import MarketScope
from taos.tools.builtin.trading_context import text
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "market"
MAX_DEPTH = 10
MAX_CANDLES = 50
_INDICATORS = ("sma", "ema", "rsi", "atr", "bollinger", "vwap")
_SYMBOL = {"type": "string", "description": "symbol like BTC/USDT"}
_TIMEFRAME = {"type": "string", "enum": sorted(TIMEFRAMES)}


def register_market_tools(registry: ToolRegistry, ctx: MarketScope) -> None:
    def get_price(symbol: str) -> dict[str, object]:
        quote = ctx.market.quote(ctx.require_symbol(symbol))
        if quote is None:
            raise ValueError(f"no price for {symbol} yet")
        age = (ctx.clock() - quote.source_ts).total_seconds()
        return {
            "symbol": symbol,
            "bid": text(quote.bid),
            "ask": text(quote.ask),
            "mid": text(quote.mid),
            "spread": text(quote.spread),
            "age_s": round(age, 1),
        }

    def get_order_book(symbol: str, depth: int = 5) -> dict[str, object]:
        book = ctx.market.book(ctx.require_symbol(symbol))
        if book is None:
            raise ValueError(f"no order book for {symbol}")
        levels = min(max(depth, 1), MAX_DEPTH)
        return {
            "symbol": symbol,
            "bids": [[text(p), text(q)] for p, q in book.bids[:levels]],
            "asks": [[text(p), text(q)] for p, q in book.asks[:levels]],
            "depth_1pct_buy": text(book.depth_within(Decimal(1), "buy")),
            "depth_1pct_sell": text(book.depth_within(Decimal(1), "sell")),
        }

    def get_candles(symbol: str, timeframe: str, limit: int = 20) -> dict[str, object]:
        candles = ctx.market.candles(ctx.require_symbol(symbol), timeframe, min(limit, MAX_CANDLES))
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "columns": ["open_time", "open", "high", "low", "close", "volume", "closed"],
            "rows": [
                [
                    c.open_time.isoformat(),
                    text(c.open),
                    text(c.high),
                    text(c.low),
                    text(c.close),
                    text(c.volume),
                    c.closed,
                ]
                for c in candles
            ],
        }

    def get_indicator(
        symbol: str, timeframe: str, name: str, period: int = 14
    ) -> dict[str, object]:
        candles = [
            c for c in ctx.market.candles(ctx.require_symbol(symbol), timeframe, 200) if c.closed
        ]
        return {"symbol": symbol, "timeframe": timeframe, **_indicator(name, period, candles)}

    def get_funding(symbol: str) -> dict[str, object]:
        source = getattr(ctx.market, "funding_rate", None)
        if not callable(source):
            raise ValueError("funding rates exist only on perpetual-futures venues")
        rate = cast("Decimal", source(ctx.require_symbol(symbol)))
        return {
            "symbol": symbol,
            "funding_rate_per_hour": text(rate),
            "meaning": "positive: longs pay shorts every hour; negative: shorts pay longs",
        }

    entries = (
        (
            "get_funding",
            "Current hourly funding rate of a perpetual futures symbol.",
            {"symbol": _SYMBOL},
            ["symbol"],
            get_funding,
        ),
        (
            "get_price",
            "Best bid/ask, mid, spread and age of the latest price.",
            {"symbol": _SYMBOL},
            ["symbol"],
            get_price,
        ),
        (
            "get_order_book",
            "Top order book levels (max 10) and depth within 1% of mid.",
            {"symbol": _SYMBOL, "depth": {"type": "integer", "minimum": 1, "maximum": MAX_DEPTH}},
            ["symbol"],
            get_order_book,
        ),
        (
            "get_candles",
            "Recent OHLCV candles (max 50, compact rows).",
            {
                "symbol": _SYMBOL,
                "timeframe": _TIMEFRAME,
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_CANDLES},
            },
            ["symbol", "timeframe"],
            get_candles,
        ),
        (
            "get_indicator",
            "Technical indicator on closed candles: last value plus a few points.",
            {
                "symbol": _SYMBOL,
                "timeframe": _TIMEFRAME,
                "name": {"type": "string", "enum": list(_INDICATORS)},
                "period": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            ["symbol", "timeframe", "name"],
            get_indicator,
        ),
    )
    for name, description, properties, required, handler in entries:
        registry.register(
            ToolEntry(
                name=name,
                toolset=TOOLSET,
                description=description,
                schema={
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                handler=handler,
                timeout_s=15,
            )
        )


def _indicator(name: str, period: int, rows: list[Candle]) -> dict[str, object]:
    closes = [c.close for c in rows]
    if name == "sma":
        return ind.summarise("sma", ind.sma(closes, period))
    if name == "ema":
        return ind.summarise("ema", ind.ema(closes, period))
    if name == "rsi":
        return ind.summarise("rsi", ind.rsi(closes, period))
    if name == "atr":
        return ind.summarise("atr", ind.atr(rows, period))
    if name == "bollinger":
        bands = ind.bollinger(closes, period)
        last = bands[-1] if bands else None
        return {
            "indicator": "bollinger",
            "mid": text(last[0]) if last else None,
            "upper": text(last[1]) if last else None,
            "lower": text(last[2]) if last else None,
        }
    value = ind.vwap(rows[-period:])
    return {"indicator": "vwap", "last": text(value)}
