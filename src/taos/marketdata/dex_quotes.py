"""Sumber data DEX berbasis quote swap (F7): dipakai bersama Jupiter (Solana) dan Uniswap v3 (EVM).

Subkelas hanya menyediakan `swap_quote` (quote segar untuk satu swap). Semua yang lain sama:
- harga dan book sintetis, untuk `BASE/QUOTE` dan ukuran acuan N (token quote): level k = quote
  beli ExactIn `N x m_k` QUOTE -> q_k BASE, lalu quote jual ExactIn q_k BASE -> p_k QUOTE.
  Ask = harga marginal biaya beli antar-level, bid = harga marginal hasil jual;
- `quote()` = level pertama (bid p_1/q_1, ask N.m_1/q_1); `order_book()` = semua level, supaya
  R7 (estimasi slippage) dan R13 (likuiditas) punya kedalaman nyata dari router/pool;
- quote di-cache `quote_ttl` (hemat batas laju API publik gratis);
- candle tidak ada di DEX: diteruskan ke sumber acuan (Binance publik) memakai simbol `reference`
  token base lalu diberi label venue/simbol TAOS. Harga eksekusi selalu dari quote DEX.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from taos.domain.onchain import Token
from taos.domain.types import Candle, Level, MarketRules, OrderBook, PriceQuote
from taos.marketdata.source import MarketDataError


class UnknownSymbolError(MarketDataError, KeyError):
    """Simbol/token tidak ada di registry venue: tidak pernah dikirim ke DEX."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)

    def __str__(self) -> str:
        return str(self.args[0])


class CandleSource(Protocol):
    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...


@dataclass(frozen=True)
class LadderSettings:
    quote_notional: Decimal = Decimal(100)
    book_multiples: tuple[int, ...] = (1, 10)
    quote_ttl: timedelta = timedelta(seconds=5)
    min_notional: Decimal = Decimal(1)


@dataclass(frozen=True)
class SwapQuote:
    """Quote untuk satu swap, jumlah dalam token (bukan unit).

    `network_fee`: fee jaringan dalam token native (ETH) bila sumber menghitungnya per quote
    (EVM: gas); None = venue memakai fee tetap (Solana: lamport dasar + prioritas).
    """

    input: Token
    output: Token
    in_amount: Decimal
    out_amount: Decimal
    price_impact_pct: Decimal  # persen
    received_ts: datetime
    network_fee: Decimal | None = None
    fee_tier: int | None = None  # EVM: tier pool Uniswap v3 terpilih


@dataclass(frozen=True)
class _Leg:
    """Satu level ladder: beli `cost` QUOTE -> `qty` BASE, jual `qty` BASE -> `proceeds`."""

    cost: Decimal
    qty: Decimal
    proceeds: Decimal
    fetched: datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


class QuoteLadderSource:
    """MarketDataSource DEX: quote/book/candle/aturan dari `swap_quote` subkelas."""

    venue = "dex"

    def __init__(
        self,
        tokens: Mapping[str, Token],
        reference: CandleSource,
        settings: LadderSettings,
        clock: Callable[[], datetime],
        native_id: str,
    ) -> None:
        self.tokens = dict(tokens)
        self.reference = reference
        self.settings = settings
        self._clock = clock
        self._native_id = native_id
        self._legs: dict[tuple[str, int], _Leg] = {}
        # Feed harga, feed guardian, dan venue berbagi satu sumber dari thread berbeda.
        self._lock = threading.RLock()

    def swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, exact_out: bool = False
    ) -> SwapQuote:  # pragma: no cover - diimplementasikan subkelas
        raise NotImplementedError

    @property
    def native_token(self) -> Token | None:
        """Token pembayar fee jaringan di registry (SOL / WETH), None bila tidak terdaftar."""
        return next((t for t in self.tokens.values() if t.mint == self._native_id), None)

    # --- MarketDataSource ------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        base, quote = self.pair(symbol)
        leg = self._leg(base, quote, self.settings.book_multiples[0])
        bid, ask = leg.proceeds / leg.qty, leg.cost / leg.qty
        if bid > ask:
            raise MarketDataError(f"crossed {self.venue} quote for {symbol}", transient=True)
        return PriceQuote(self.venue, symbol, bid, ask, (bid + ask) / 2, leg.fetched, leg.fetched)

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        base, quote = self.pair(symbol)
        multiples = self.settings.book_multiples[: max(depth, 1)]
        legs = [self._leg(base, quote, m) for m in multiples]
        oldest = min(leg.fetched for leg in legs)
        asks, bids = _levels(legs)
        return OrderBook(self.venue, symbol, bids, asks, oldest, oldest)

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        base, _quote = self.pair(symbol)
        if base.reference is None:
            raise UnknownSymbolError(f"{base.symbol} has no reference symbol for candles")
        rows = self.reference.candles(base.reference, timeframe, since=since, limit=limit)
        return [replace(c, venue=self.venue, symbol=symbol) for c in rows]

    def market_rules(self, symbol: str) -> MarketRules:
        base, quote = self.pair(symbol)
        return MarketRules(
            symbol=symbol, base=base.symbol, quote=quote.symbol, tick_size=quote.step,
            lot_size=base.step, min_qty=base.step, min_notional=self.settings.min_notional,
        )  # fmt: skip

    def pair(self, symbol: str) -> tuple[Token, Token]:
        base, sep, quote = symbol.partition("/")
        if not sep or base not in self.tokens or quote not in self.tokens:
            raise UnknownSymbolError(f"{symbol} is not in the venue token registry")
        return self.tokens[base], self.tokens[quote]

    # --- ladder ----------------------------------------------------------------------------

    def _leg(self, base: Token, quote: Token, multiple: int) -> _Leg:
        key = (f"{base.symbol}/{quote.symbol}", multiple)
        with self._lock:
            cached = self._legs.get(key)
            if cached is not None and self._clock() - cached.fetched < self.settings.quote_ttl:
                return cached
            cost = self.settings.quote_notional * multiple
            buy = self.swap_quote(quote.symbol, base.symbol, cost)
            sell = self.swap_quote(base.symbol, quote.symbol, buy.out_amount)
            if buy.out_amount <= 0 or sell.out_amount <= 0:
                raise MarketDataError(f"empty {self.venue} quote for {key[0]}", transient=True)
            leg = _Leg(buy.in_amount, buy.out_amount, sell.out_amount, buy.received_ts)
            self._legs[key] = leg
            return leg


def _levels(legs: list[_Leg]) -> tuple[tuple[Level, ...], tuple[Level, ...]]:
    """Harga marginal antar-level; dipaksa monoton (konservatif) agar book selalu valid."""
    asks: list[Level] = []
    bids: list[Level] = []
    previous = _Leg(Decimal(0), Decimal(0), Decimal(0), legs[0].fetched)
    for leg in legs:
        qty = leg.qty - previous.qty
        if qty <= 0:
            continue
        ask = (leg.cost - previous.cost) / qty
        bid = (leg.proceeds - previous.proceeds) / qty
        asks.append((max(ask, asks[-1][0]) if asks else ask, qty))
        bids.append((min(bid, bids[-1][0]) if bids else bid, qty))
        previous = leg
    return tuple(asks), tuple(bids)
