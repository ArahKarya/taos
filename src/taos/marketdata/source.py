"""Kontrak sumber data pasar dan timeframe yang didukung."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Protocol

from taos.domain.types import Candle, MarketRules, OrderBook, PriceQuote

TIMEFRAMES: Mapping[str, timedelta] = MappingProxyType(
    {
        "1m": timedelta(minutes=1),
        "5m": timedelta(minutes=5),
        "15m": timedelta(minutes=15),
        "1h": timedelta(hours=1),
        "4h": timedelta(hours=4),
        "1d": timedelta(days=1),
    }
)


def timeframe_delta(timeframe: str) -> timedelta:
    try:
        return TIMEFRAMES[timeframe]
    except KeyError:
        raise ValueError(f"unsupported timeframe {timeframe!r}; use {sorted(TIMEFRAMES)}") from None


class MarketDataError(Exception):
    def __init__(self, message: str, *, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


class RateLimitedError(MarketDataError):
    """HTTP 418/429: bursa meminta berhenti. `retry_after_s` dari header Retry-After bila ada."""

    def __init__(self, message: str, *, status: int, retry_after_s: int | None) -> None:
        super().__init__(message, transient=True)
        self.status = status
        self.retry_after_s = retry_after_s


class MarketDataSource(Protocol):
    venue: str

    def quote(self, symbol: str) -> PriceQuote: ...

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook: ...

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...

    def market_rules(self, symbol: str) -> MarketRules: ...
