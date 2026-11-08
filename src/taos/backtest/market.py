"""Pasar simulasi untuk backtest: jam yang dikendalikan dan harga dari candle historis.

Satu objek melayani semua peran yang di live dipegang feed, book, dan market data: quote dan book
untuk Risk Engine dan paper venue, ATR untuk R18, candle untuk strategi, dan feed stop guardian.
Candle hanya terlihat setelah waktu tutupnya lewat, sehingga strategi tidak bisa melihat masa
depan (FR-SKL-06).

Harga simulasi selalu segar dan book selalu dalam: jalur data basi, feed guardian macet, dan
likuiditas tipis (R6/R13) tidak teruji di backtest; itu tugas test paper dan simulasi OMS.
"""

import bisect
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from taos.domain.types import Candle, MarketRules, OrderBook, PriceQuote
from taos.marketdata.indicators import atr
from taos.marketdata.source import timeframe_delta

_BPS = Decimal(10_000)
# Kedalaman book simulasi: fill tidak dibatasi likuiditas; slippage konstan yang menanggung biaya.
BOOK_DEPTH = Decimal(10) ** 12
ATR_TIMEFRAME = "1h"  # sama dengan runtime live (R18 memakai ATR 1h)
ATR_PERIOD = 14


@dataclass
class SimClock:
    now: datetime

    def __call__(self) -> datetime:
        return self.now


@dataclass
class _Series:
    candles: tuple[Candle, ...]
    closes_at: list[datetime] = field(default_factory=list[datetime])

    def __post_init__(self) -> None:
        self.closes_at = [c.open_time + timeframe_delta(c.timeframe) for c in self.candles]

    def closed_by(self, now: datetime, limit: int) -> list[Candle]:
        end = bisect.bisect_right(self.closes_at, now)
        return list(self.candles[max(0, end - limit) : end])


class SimMarket:
    venue = "binance"

    def __init__(
        self,
        candles: Mapping[tuple[str, str], tuple[Candle, ...]],
        rules: Mapping[str, MarketRules],
        clock: SimClock,
        *,
        slippage_bps: Decimal,
    ) -> None:
        self._series = {key: _Series(rows) for key, rows in candles.items()}
        self._rules = dict(rules)
        self._clock = clock
        self._slip = slippage_bps / _BPS
        self._prices: dict[str, Decimal] = {}

    def set_price(self, symbol: str, price: Decimal) -> None:
        self._prices[symbol] = price

    def price(self, symbol: str) -> Decimal | None:
        return self._prices.get(symbol)

    # --- MarketView (risk/OMS) dan feed guardian ------------------------------------------

    def quote(self, symbol: str) -> PriceQuote | None:
        price = self._prices.get(symbol)
        if price is None:
            return None
        now = self._clock()
        bid, ask = price * (1 - self._slip), price * (1 + self._slip)
        return PriceQuote(self.venue, symbol, bid, ask, price, now, now)

    def latest(self, symbol: str) -> PriceQuote | None:
        return self.quote(symbol)

    def is_stale(self, symbol: str, max_age: timedelta) -> bool:
        del max_age
        return symbol not in self._prices

    def book(self, symbol: str) -> OrderBook | None:
        quote = self.quote(symbol)
        if quote is None:
            return None
        levels_bid = ((quote.bid, BOOK_DEPTH),)
        levels_ask = ((quote.ask, BOOK_DEPTH),)
        return OrderBook(
            self.venue, symbol, levels_bid, levels_ask, quote.source_ts, quote.source_ts
        )

    def atr(self, symbol: str) -> Decimal | None:
        series = self._series.get((symbol, ATR_TIMEFRAME))
        if series is None:
            return None
        values = atr(series.closed_by(self._clock(), ATR_PERIOD * 3), ATR_PERIOD)
        return values[-1] if values else None

    # --- BookSource (paper venue) ----------------------------------------------------------

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        del depth
        book = self.book(symbol)
        if book is None:
            raise LookupError(f"no simulated price for {symbol} yet")
        return book

    def market_rules(self, symbol: str) -> MarketRules:
        return self._rules[symbol]

    # --- StrategyMarket --------------------------------------------------------------------

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        series = self._series.get((symbol, timeframe))
        return series.closed_by(self._clock(), limit) if series else []
