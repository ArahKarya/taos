"""Konteks bersama toolset market/account/trade/journal.

Semua angka dari model diterima sebagai string desimal (skema JSON), tidak pernah sebagai angka
JSON, sehingga float tidak bisa masuk ke jalur uang dari sisi LLM.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol

from taos.domain.types import Candle, OrderBook, PriceQuote
from taos.oms.oms import Oms

DECIMAL_PATTERN = r"^[0-9]+(\.[0-9]+)?$"
DECIMAL_STRING = {
    "type": "string",
    "pattern": DECIMAL_PATTERN,
    "description": 'decimal number written as a string, e.g. "0.01"',
}


class MarketReader(Protocol):
    def quote(self, symbol: str) -> PriceQuote | None: ...

    def book(self, symbol: str) -> OrderBook | None: ...

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]: ...


@dataclass(frozen=True)
class TradingContext:
    oms: Oms
    market: MarketReader
    venue: str
    symbols: tuple[str, ...]
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    # Diisi saat agent bertindak untuk strategi (llm_full): intent tertaut ke sinyal dan
    # dievaluasi dengan risk_overrides strategi itu.
    strategy_id: str = ""
    signal_id: str | None = None

    def require_symbol(self, symbol: str) -> str:
        if symbol not in self.symbols:
            allowed = ", ".join(self.symbols) or "(none configured)"
            raise ValueError(f"unknown symbol {symbol!r}; tradable symbols: {allowed}")
        return symbol


def to_decimal(value: str, name: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{name} must be a decimal string") from None
    if not parsed.is_finite() or parsed <= 0:
        raise ValueError(f"{name} must be > 0")
    return parsed


def text(value: Decimal | None) -> str | None:
    return None if value is None else format(value.normalize(), "f")
