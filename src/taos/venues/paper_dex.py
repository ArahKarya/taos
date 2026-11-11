"""Paper DEX venue (F7, B42/B44/B47): swap spot lewat quote DEX nyata (Jupiter / Uniswap v3).

Logika bersama di `QuoteDexVenue`, apa pun chain-nya (sumber quote = `QuoteLadderSource`):
- Hanya order market (swap). Limit/stop ditolak: DEX tidak punya stop native, jadi
  `native_stop=False` dan stop guardian TAOS yang menjaga posisi (hanya selama proses hidup).
- Fill dihitung dari quote segar untuk ukuran order yang sebenarnya: beli = ExactOut qty BASE
  (biaya = input), jual = ExactIn qty BASE (hasil = output). Fee pool/route sudah ada di dalam
  quote, jadi tidak ada `fee_bps` tambahan.
- Batas harga: price impact quote dan deviasi harga fill dari mid quote acuan tidak boleh
  melewati `slippage_bps` (order pembuka) atau `risk.emergency_slippage_pct` (order pengurang:
  exit guardian/panic tidak boleh tertahan oleh batas yang sempit, tetapi tetap dibatasi R7).
- Fee jaringan dalam token native (SOL / ETH) DIKONVERSI ke token quote (harga native dari fill
  bila base = token native, selain itu dari quote NATIVE/QUOTE) dan dibulatkan ke atas ke unit
  token quote. Dicatat sebagai fee dalam quote: OMS sudah menilai fee quote dengan benar (biaya
  masuk / PnL realisasi), dan venue tidak perlu menyimpan saldo native terpisah untuk gas.
  Solana (`PaperDexVenue`): 5000 lamport dasar + `priority_fee_lamports`, tetap per swap.
  EVM: `SwapQuote.network_fee` = gas dari quote (lihat `taos.marketdata.uniswap_v3`).
- Short ditolak: jual hanya sampai saldo BASE yang dimiliki. Qty harus kelipatan unit on-chain.
- Quote diambil DI LUAR transaksi SQLite (jaringan + pembatas laju bisa menunggu beberapa detik).
"""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Protocol

from taos.domain.onchain import BASE_FEE_LAMPORTS, Token, from_units
from taos.domain.rounding import validate_order
from taos.domain.types import MarketRules, OrderBook, PriceQuote, VenueAck
from taos.marketdata.dex_quotes import SwapQuote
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
_LABELS = {"jupiter": "Jupiter", "uniswap_v3": "Uniswap v3"}


class DexQuoteSource(Protocol):
    """Yang dibutuhkan paper DEX dari sumber quote (`QuoteLadderSource`)."""

    @property
    def venue(self) -> str: ...

    @property
    def tokens(self) -> Mapping[str, Token]: ...

    @property
    def native_token(self) -> Token | None: ...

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


class QuoteDexVenue(PaperVenue):
    """Paper swap dari quote DEX. Fee jaringan = `SwapQuote.network_fee` (wajib ada)."""

    def __init__(  # noqa: PLR0913 - keyword-only selain identitas, sumber, dan koneksi
        self,
        name: str,
        source: DexQuoteSource,
        connection: sqlite3.Connection,
        *,
        slippage_bps: int,
        emergency_slippage_pct: Decimal,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        no_stop = VenueCapabilities(native_stop=False)
        super().__init__(name, source, connection, capabilities=no_stop, fee_bps=_ZERO,
                         clock=clock)  # fmt: skip
        self._dex = source
        self._label = _LABELS.get(source.venue, source.venue)
        self._opening_limit_pct = Decimal(slippage_bps) / _HUNDRED
        self._reducing_limit_pct = emergency_slippage_pct

    def is_tradable(self, symbol: str) -> bool:
        # Quote (ter-cache) cukup; book penuh menghabiskan batas laju API gratis.
        try:
            self._dex.quote(symbol)
        except Exception:
            return False
        return True

    def _native_fee(self, swap: SwapQuote) -> Decimal:
        """Fee jaringan swap dalam token native. Tanpa angka = tolak (fail-closed)."""
        if swap.network_fee is None:
            raise VenueError(f"{self._label} quote has no network fee", transient=False)
        return swap.network_fee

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
            fee = self._network_fee(base, quote_token, value / order.qty, swap)
        except MarketDataError as exc:
            raise VenueError(f"{self._label} quote failed: {exc}",
                             transient=exc.transient) from None  # fmt: skip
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

    def _network_fee(
        self, base: Token, quote_token: Token, fill_price: Decimal, swap: SwapQuote
    ) -> Decimal:
        native = self._dex.native_token
        if native is None:  # config validation mewajibkan token native; jaga-jaga fail-closed
            raise VenueError("native fee token is not registered; cannot value fees",
                             transient=False)  # fmt: skip
        fee_native = self._native_fee(swap)
        if base.mint == native.mint:
            native_price = fill_price
        else:
            native_price = self._dex.quote(f"{native.symbol}/{quote_token.symbol}").bid
        return (fee_native * native_price).quantize(quote_token.step, rounding=ROUND_CEILING)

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


class PaperDexVenue(QuoteDexVenue):
    """Solana (F7-1): fee jaringan tetap = 5000 lamport dasar + `priority_fee_lamports` per swap."""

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
        super().__init__(name, source, connection, slippage_bps=slippage_bps,
                         emergency_slippage_pct=emergency_slippage_pct, clock=clock)  # fmt: skip
        self._fee_sol = from_units(BASE_FEE_LAMPORTS + priority_fee_lamports, _SOL_DECIMALS)

    def _native_fee(self, swap: SwapQuote) -> Decimal:
        return self._fee_sol


def _pct(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")).normalize(), "f")
