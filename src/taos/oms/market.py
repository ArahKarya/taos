"""Pandangan pasar untuk OMS dan snapshot risk: quote, book, ATR (dari cache, bukan LLM)."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Protocol

from taos.domain.types import OrderBook, PriceQuote


class MarketView(Protocol):
    def quote(self, symbol: str) -> PriceQuote | None: ...

    def book(self, symbol: str) -> OrderBook | None: ...

    def atr(self, symbol: str) -> Decimal | None: ...


class StaticMarket:
    """MarketView yang nilainya diatur langsung (test, dan feed yang disimulasikan macet)."""

    def __init__(
        self,
        quotes: Mapping[str, PriceQuote] | None = None,
        books: Mapping[str, OrderBook] | None = None,
        atr: Mapping[str, Decimal] | None = None,
    ) -> None:
        self.quotes: dict[str, PriceQuote] = dict(quotes or {})
        self.books: dict[str, OrderBook] = dict(books or {})
        self.atrs: dict[str, Decimal] = dict(atr or {})

    def quote(self, symbol: str) -> PriceQuote | None:
        return self.quotes.get(symbol)

    def book(self, symbol: str) -> OrderBook | None:
        return self.books.get(symbol)

    def atr(self, symbol: str) -> Decimal | None:
        return self.atrs.get(symbol)
