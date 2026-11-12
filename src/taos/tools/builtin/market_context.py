"""Konteks toolset `market` saja: pembaca pasar + allowlist, tanpa OMS.

`TradingContext` (agent trading) memenuhi protokol `MarketScope` juga; pekerja papan pipeline di
shadow/live (B57) memakai `MarketContext` sehingga tidak memegang referensi ke OMS sama sekali.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from taos.domain.types import Candle, OrderBook, PriceQuote


class MarketReader(Protocol):
    def quote(self, symbol: str) -> PriceQuote | None: ...

    def book(self, symbol: str) -> OrderBook | None: ...

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]: ...


class MarketScope(Protocol):
    @property
    def market(self) -> MarketReader: ...

    @property
    def clock(self) -> Callable[[], datetime]: ...

    def require_symbol(self, symbol: str) -> str: ...


def require_symbol(symbols: tuple[str, ...], symbol: str) -> str:
    if symbol not in symbols:
        allowed = ", ".join(symbols) or "(none configured)"
        raise ValueError(f"unknown symbol {symbol!r}; tradable symbols: {allowed}")
    return symbol


@dataclass(frozen=True)
class MarketContext:
    market: MarketReader
    venue: str
    symbols: tuple[str, ...]
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def require_symbol(self, symbol: str) -> str:
        return require_symbol(self.symbols, symbol)
