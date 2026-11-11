"""Paper DEX venue (F7-1, B42/B44): swap spot di Solana lewat quote Jupiter yang nyata.

- Hanya order market (swap). Limit/stop ditolak: DEX tidak punya stop native, jadi
  `native_stop=False` dan stop guardian TAOS yang menjaga posisi (hanya selama proses hidup).
- Fill dihitung dari quote Jupiter segar untuk ukuran order yang sebenarnya: beli = ExactOut qty
  BASE (biaya = `inAmount`), jual = ExactIn qty BASE (hasil = `outAmount`). Fee pool/route sudah
  ada di dalam quote, jadi tidak ada `fee_bps` tambahan.
- Batas harga: price impact Jupiter dan deviasi harga fill dari mid quote acuan tidak boleh
  melewati `slippage_bps` (order pembuka) atau `risk.emergency_slippage_pct` (order pengurang:
  exit guardian/panic tidak boleh tertahan oleh batas yang sempit, tetapi tetap dibatasi R7).
- Fee jaringan Solana = 5000 lamport dasar + `priority_fee_lamports`, DIKONVERSI ke token quote
  (harga SOL dari fill bila base = SOL, selain itu dari quote SOL/QUOTE) dan dibulatkan ke atas ke
  unit token quote. Dicatat sebagai fee dalam quote: OMS sudah menilai fee quote dengan benar
  (biaya masuk / PnL realisasi), dan venue tidak perlu menyimpan saldo SOL terpisah untuk gas.
- Short ditolak: jual hanya sampai saldo BASE yang dimiliki. Qty harus kelipatan unit on-chain.
- Quote diambil DI LUAR transaksi SQLite (jaringan + pembatas laju bisa menunggu beberapa detik).
"""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Protocol

from taos.domain.onchain import BASE_FEE_LAMPORTS, NATIVE_SOL_MINT, Token, from_units
from taos.domain.rounding import validate_order
from taos.domain.types import MarketRules, OrderBook, PriceQuote, VenueAck
from taos.marketdata.jupiter import SwapQuote
from taos.marketdata.source import MarketDataError
from taos.venues.base import OrderRequest, VenueCapabilities, VenueError
from taos.venues.paper import (
    PaperVenue,
    _ack,  # pyright: ignore[reportPrivateUsage]
    _as_intent,  # pyright: ignore[reportPrivateUsage]
    _Order,  # pyright: ignore[reportPrivateUsage]
)

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_SOL_DECIMALS = 9


class DexQuoteSource(Protocol):
    """Yang dibutuhkan paper DEX dari `JupiterQuoteSource`."""

    @property
    def tokens(self) -> Mapping[str, Token]: ...

    def quote(self, symbol: str) -> PriceQuote: ...

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook: ...

    def market_rules(self, symbol: str) -> MarketRules: ...

    def pair(self, symbol: str) -> tuple[Token, Token]: ...

    def swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, exact_out: bool = False
    ) -> SwapQuote: ...


@dataclass(frozen=True)
class _Swap:
    """Hasil quote yang siap dibukukan: qty BASE, nilai QUOTE (sebelum fee), fee QUOTE."""

    qty: Decimal
    value: Decimal
    fee: Decimal

    @property
    def price(self) -> Decimal:
        return self.value / self.qty


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PaperDexVenue(PaperVenue):
    def __init__(  # noqa: PLR0913 - keyword-only selain identitas, sumber, dan koneksi
        self,
        name: str,
        source: DexQuoteSource,
        connection: sqlite3.Connection,
        *,
        slippage_bps: int,
        emergency_slippage_pct: Decimal,
        priority_fee_lamports: int,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        no_stop = VenueCapabilities(native_stop=False)
        super().__init__(name, source, connection, capabilities=no_stop, fee_bps=_ZERO,
                         clock=clock)  # fmt: skip
        self._dex = source
        self._opening_limit_pct = Decimal(slippage_bps) / _HUNDRED
        self._reducing_limit_pct = emergency_slippage_pct
        self._fee_sol = from_units(BASE_FEE_LAMPORTS + priority_fee_lamports, _SOL_DECIMALS)

    def is_tradable(self, symbol: str) -> bool:
        # Quote (ter-cache) cukup; book penuh menghabiskan batas laju API gratis.
        try:
            self._dex.quote(symbol)
        except Exception:
            return False
        return True

    # --- penempatan ------------------------------------------------------------------------

    def _place(self, order: OrderRequest) -> VenueAck:
        self._maybe_fail("place")
        existing = self._load(order.client_order_id)
        if existing is not None:
            return _ack(existing)  # idempoten (FR-OMS-02): tidak pernah swap dua kali
        problem = self._reject_reason(order)
        swap: _Swap | str | None = None
        if problem is None:
            swap = self._quote_swap(order)  # jaringan: di luar transaksi DB
        with self._tx():
            if problem is not None or isinstance(swap, str):
                return self._store_rejected(order, problem or str(swap))
            assert swap is not None  # noqa: S101 - dipersempit untuk pyright
            return _ack(self._book_swap(order, swap))

    def _reject_reason(self, order: OrderRequest) -> str | None:
        if order.type != "market":
            return "DEX venue accepts market (swap) orders only; stops are guarded by TAOS"
        try:
            rules = self.market_rules(order.symbol)
        except LookupError:
            return f"unknown symbol {order.symbol}"
        if order.side == "sell" and order.qty > self._free(rules.base):
            return f"cannot sell more {rules.base} than held (no shorts on DEX)"
        quote = self._dex.quote(order.symbol)
        reference = quote.ask if order.side == "buy" else quote.bid
        problems = validate_order(_as_intent(self.name, order), rules, reference_price=reference)
        return "; ".join(problems) if problems else None

    def _quote_swap(self, order: OrderRequest) -> _Swap | str:
        try:
            base, quote_token = self._dex.pair(order.symbol)
            mid = self._dex.quote(order.symbol).mid
            if order.side == "buy":
                swap = self._dex.swap_quote(quote_token.symbol, base.symbol, order.qty,
                                            exact_out=True)  # fmt: skip
                value = swap.in_amount
            else:
                swap = self._dex.swap_quote(base.symbol, quote_token.symbol, order.qty)
                value = swap.out_amount
            problem = self._impact_problem(order, swap, value / order.qty, mid)
            if problem is not None:
                return problem
            fee = self._network_fee(base, quote_token, value / order.qty)
        except MarketDataError as exc:
            raise VenueError(f"Jupiter quote failed: {exc}", transient=exc.transient) from None
        return _Swap(order.qty, value, fee)

    def _impact_problem(
        self, order: OrderRequest, swap: SwapQuote, price: Decimal, mid: Decimal
    ) -> str | None:
        sign = 1 if order.side == "buy" else -1
        deviation = max(_ZERO, (price - mid) * sign / mid * _HUNDRED)
        adverse = max(swap.price_impact_pct, deviation)
        limit = self._reducing_limit_pct if order.reduce_only else self._opening_limit_pct
        if adverse <= limit:
            return None
        return (f"price impact {_pct(adverse)}% exceeds the {_pct(limit)}% limit"
                f" ({'emergency' if order.reduce_only else 'slippage_bps'})")  # fmt: skip

    def _network_fee(self, base: Token, quote_token: Token, fill_price: Decimal) -> Decimal:
        if base.mint == NATIVE_SOL_MINT:
            sol_price = fill_price
        else:
            tokens = self._dex.tokens.values()
            sol_symbol = next((t.symbol for t in tokens if t.mint == NATIVE_SOL_MINT), None)
            if sol_symbol is None:  # config validation mewajibkan SOL; jaga-jaga fail-closed
                raise VenueError("native SOL is not registered; cannot value fees", transient=False)
            sol_price = self._dex.quote(f"{sol_symbol}/{quote_token.symbol}").bid
        return (self._fee_sol * sol_price).quantize(quote_token.step, rounding=ROUND_CEILING)

    # --- pembukuan -------------------------------------------------------------------------

    def _book_swap(self, order: OrderRequest, swap: _Swap) -> _Order:
        rules = self.market_rules(order.symbol)
        if order.side == "buy":
            needed = swap.value + swap.fee
            if self._free(rules.quote) < needed:
                return self._store_rejected_order(order, f"insufficient {rules.quote}")
            self._adjust(rules.quote, free=-needed)
            self._adjust(rules.base, free=swap.qty)
        else:
            if self._free(rules.base) < swap.qty:  # saldo berubah sejak dicek (thread lain)
                return self._store_rejected_order(order, f"insufficient {rules.base}")
            if swap.value <= swap.fee:
                return self._store_rejected_order(order, "swap proceeds do not cover the fee")
            self._adjust(rules.base, free=-swap.qty)
            self._adjust(rules.quote, free=swap.value - swap.fee)
        placed = self._insert(order, "SUBMITTED", "", _ZERO)
        self._insert_fill(placed, swap.price, swap.qty, swap.fee, rules.quote)
        return self._update(placed, status="FILLED", filled_qty=swap.qty)


def _pct(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")).normalize(), "f")
