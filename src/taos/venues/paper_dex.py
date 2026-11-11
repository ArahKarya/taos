"""Paper DEX venue (F7, B42/B44/B47): swap spot lewat quote DEX nyata (Jupiter / Uniswap v3).

Logika bersama di `QuoteDexVenue`, apa pun chain-nya (sumber quote = `QuoteLadderSource`):
- Hanya order market (swap). Limit/stop ditolak: DEX tidak punya stop native, jadi
  `native_stop=False` dan stop guardian TAOS yang menjaga posisi (hanya selama proses hidup).
- Fill dihitung dari quote segar untuk ukuran order yang sebenarnya: beli = ExactOut qty BASE
  (biaya = input), jual = ExactIn qty BASE (hasil = output). Jumlah yang dikutip harus sama
  persis dengan qty order (review L1). Fee pool/route sudah ada di dalam quote. ExactOut lebih
  sering tidak punya rute daripada ExactIn (review L5).
- Batas harga (review M1): order pembuka ditolak bila price impact ATAU deviasi harga fill dari
  mid quote ter-cache > `slippage_bps`. Order pengurang (exit guardian/panic) hanya dinilai dari
  price impact quote segar terhadap `risk.emergency_slippage_pct`: mid ter-cache bisa tertinggal
  saat harga jatuh, dan exit tidak boleh tertahan karenanya.
- Exit yang terlalu besar (review H2): bila impact jual > batas darurat, venue mengisi potongan
  terbesar yang muat (qty x batas / impact x 0.8, lalu dicek dengan quote kedua); order berakhir
  `EXPIRED` dengan fill sebagian, jadi posisi mengecil tiap putaran guardian alih-alih macet.
  Exit yang tetap gagal membuat simbol itu menunggu (2, 4, 8 ... maks 30 s) dan selama itu exit
  berikutnya ditolak cepat tanpa permintaan ke penyedia quote, supaya jalur order tidak habis
  dan feed guardian tidak kelaparan.
- Fee jaringan dalam token native (SOL / ETH) DIKONVERSI ke token quote (harga native dari fill
  bila base = token native, selain itu dari pasar acuan) dan dibulatkan ke atas ke unit token
  quote. Dicatat sebagai fee dalam quote (OMS menilai fee quote dengan benar).
  Solana (`PaperDexVenue`): 5000 lamport dasar + `priority_fee_lamports`, tetap per swap.
  EVM: `SwapQuote.network_fee` = gas dari quote (lihat `taos.marketdata.uniswap_v3`).
- Harga fill dikuantisasi ke 10^-12 (beli ke atas, jual ke bawah) dan saldo bergerak sebesar
  qty x harga itu, sehingga journal dan saldo venue selalu cocok persis (review L2).
- Tidak ada fee untuk swap yang gagal (B56): paper tidak pernah mensimulasikan transaksi yang
  mendarat dengan error. Setiap penolakan paper terjadi SEBELUM swap, setara penolakan venue
  live sebelum kirim (tanpa biaya); jadi paper bukan `TxFeeVenue` dan tidak membukukan apa pun.
- Short ditolak: jual hanya sampai saldo BASE yang dimiliki. Qty harus kelipatan unit on-chain.
- Quote diambil DI LUAR transaksi SQLite lewat jalur order sumber yang tidak pernah menunggu;
  kegagalan quote/budget = `VenueBackoffError` (pasti tidak ada swap, tidak dihitung breaker).
"""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Protocol

from taos.domain.onchain import BASE_FEE_LAMPORTS, Token, from_units
from taos.domain.rounding import floor_to_step, validate_order
from taos.domain.types import MarketRules, OrderBook, PriceQuote, VenueAck
from taos.marketdata.dex_quotes import SwapQuote
from taos.marketdata.source import MarketDataError
from taos.venues.base import OrderRequest, VenueBackoffError, VenueCapabilities, VenueError
from taos.venues.paper import (
    PaperVenue,
    _ack,  # pyright: ignore[reportPrivateUsage]
    _as_intent,  # pyright: ignore[reportPrivateUsage]
    _Order,  # pyright: ignore[reportPrivateUsage]
)

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_SOL_DECIMALS = 9
PRICE_STEP = Decimal("1e-12")
CHUNK_SAFETY = Decimal("0.8")  # impact tidak persis linear: potongan diperkecil 20%
BACKOFF_FIRST_S = 2
BACKOFF_MAX_S = 30


class DexQuoteSource(Protocol):
    """Yang dibutuhkan paper DEX dari sumber quote (`QuoteLadderSource`)."""

    @property
    def label(self) -> str: ...

    @property
    def tokens(self) -> Mapping[str, Token]: ...

    @property
    def native_token(self) -> Token | None: ...

    def cached_quote(self, symbol: str) -> PriceQuote | None: ...

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook: ...

    def market_rules(self, symbol: str) -> MarketRules: ...

    def pair(self, symbol: str) -> tuple[Token, Token]: ...

    def swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, exact_out: bool = False
    ) -> SwapQuote: ...

    def native_price(self) -> Decimal: ...


@dataclass(frozen=True)
class _Swap:
    """Hasil quote yang siap dibukukan: qty BASE, harga terkuantisasi, fee QUOTE."""

    qty: Decimal
    price: Decimal
    fee: Decimal

    @property
    def value(self) -> Decimal:
        return self.qty * self.price


@dataclass(frozen=True)
class _Backoff:
    failures: int
    until: datetime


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
        self._label = source.label
        self._opening_limit_pct = Decimal(slippage_bps) / _HUNDRED
        self._reducing_limit_pct = emergency_slippage_pct
        self._backoff: dict[str, _Backoff] = {}

    def is_tradable(self, symbol: str) -> bool:
        # Quote ter-cache cukup; tanpa jaringan (dipanggil di bawah oms.lock).
        try:
            return self._dex.cached_quote(symbol) is not None
        except Exception:
            return False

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
        self._check_backoff(order)
        try:
            problem = self._reject_reason(order)
            swap = self._quoted(order) if problem is None else problem  # jaringan: di luar tx
        except VenueError:
            self._record_exit_outcome(order, "quote failed")
            raise
        self._record_exit_outcome(order, swap)
        with self._tx():
            again = self._load(order.client_order_id)
            if again is not None:  # pemanggil lain dengan id sama selesai selama quote (L4)
                return _ack(again)
            if isinstance(swap, str):
                return self._store_rejected(order, swap)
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
        quote = self._fresh_quote(order.symbol)
        reference = quote.ask if order.side == "buy" else quote.bid
        problems = validate_order(_as_intent(self.name, order), rules, reference_price=reference)
        return "; ".join(problems) if problems else None

    def _fresh_quote(self, symbol: str) -> PriceQuote:
        quote = self._dex.cached_quote(symbol)
        if quote is None:
            raise VenueBackoffError(
                f"no fresh {self._label} quote for {symbol}; price feed lagging"
            )
        return quote

    def _quoted(self, order: OrderRequest) -> _Swap | str:
        try:
            return self._quote_swap(order)
        except MarketDataError as exc:
            if exc.transient:  # tidak ada quote = tidak ada swap: pasti tidak terkirim
                raise VenueBackoffError(f"{self._label} quote unavailable: {exc}") from None
            raise VenueError(f"{self._label} quote failed: {exc}", transient=False) from None

    # --- quote dan batas harga -------------------------------------------------------------

    def _quote_swap(self, order: OrderRequest) -> _Swap | str:
        swap = self._swap_quote(order, order.qty)
        problem = self._amount_problem(order, swap, order.qty)
        if problem is None:
            problem = self._impact_problem(order, swap)
        if problem is not None and order.reduce_only and order.side == "sell":
            return self._exit_chunk(order, swap, problem)
        if problem is not None:
            return problem
        return self._priced(order, order.qty, swap)

    def _swap_quote(self, order: OrderRequest, qty: Decimal) -> SwapQuote:
        base, quote_token = self._dex.pair(order.symbol)
        if order.side == "buy":
            return self._dex.swap_quote(quote_token.symbol, base.symbol, qty, exact_out=True)
        return self._dex.swap_quote(base.symbol, quote_token.symbol, qty)

    def _exit_chunk(self, order: OrderRequest, full: SwapQuote, problem: str) -> _Swap | str:
        """Exit kebesaran: isi potongan terbesar yang muat batas darurat (review H2)."""
        impact = full.price_impact_pct
        if impact <= self._reducing_limit_pct:
            return problem  # bukan masalah impact (mis. jumlah tidak cocok): jangan dipotong
        rules = self.market_rules(order.symbol)
        ratio = self._reducing_limit_pct / impact * CHUNK_SAFETY
        chunk = floor_to_step(order.qty * ratio, rules.lot_size)
        price = full.out_amount / order.qty
        if chunk < rules.min_qty or chunk * price < rules.min_notional:
            return f"{problem}; no exit chunk fits within the limit"
        swap = self._swap_quote(order, chunk)
        smaller = self._amount_problem(order, swap, chunk) or self._impact_problem(order, swap)
        if smaller is not None:
            return f"{problem}; exit chunk {chunk}: {smaller}"
        return self._priced(order, chunk, swap)

    def _amount_problem(self, order: OrderRequest, swap: SwapQuote, qty: Decimal) -> str | None:
        quoted = swap.out_amount if order.side == "buy" else swap.in_amount
        if quoted == qty:
            return None
        return f"{self._label} quote amount {quoted} does not match the requested {qty}"

    def _impact_problem(self, order: OrderRequest, swap: SwapQuote) -> str | None:
        if order.reduce_only:
            adverse, limit, label = swap.price_impact_pct, self._reducing_limit_pct, "emergency"
        else:
            price = _raw_price(order, swap)
            mid = self._fresh_quote(order.symbol).mid
            sign = 1 if order.side == "buy" else -1
            deviation = max(_ZERO, (price - mid) * sign / mid * _HUNDRED)
            adverse = max(swap.price_impact_pct, deviation)
            limit, label = self._opening_limit_pct, "slippage_bps"
        if adverse <= limit:
            return None
        return f"price impact {_pct(adverse)}% exceeds the {_pct(limit)}% limit ({label})"

    def _priced(self, order: OrderRequest, qty: Decimal, swap: SwapQuote) -> _Swap:
        base, quote_token = self._dex.pair(order.symbol)
        rounding = ROUND_CEILING if order.side == "buy" else ROUND_FLOOR
        price = (_raw_price(order, swap, qty)).quantize(PRICE_STEP, rounding=rounding)
        return _Swap(qty, price, self._network_fee(base, quote_token, price, swap))

    def _network_fee(
        self, base: Token, quote_token: Token, fill_price: Decimal, swap: SwapQuote
    ) -> Decimal:
        native = self._dex.native_token
        fee_native = self._native_fee(swap)
        is_native = native is not None and base.mint == native.mint
        native_price = fill_price if is_native else self._dex.native_price()
        return (fee_native * native_price).quantize(quote_token.step, rounding=ROUND_CEILING)

    # --- jeda exit -------------------------------------------------------------------------

    def _check_backoff(self, order: OrderRequest) -> None:
        state = self._backoff.get(order.symbol)
        if order.reduce_only and state is not None and self._clock() < state.until:
            raise VenueBackoffError(f"exit for {order.symbol} is backing off after"
                                    f" {state.failures} failed attempt(s)")  # fmt: skip

    def _record_exit_outcome(self, order: OrderRequest, swap: _Swap | str) -> None:
        if not order.reduce_only:
            return
        if not isinstance(swap, str):
            self._backoff.pop(order.symbol, None)
            return
        failures = self._backoff.get(order.symbol, _Backoff(0, self._clock())).failures + 1
        delay = min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** (failures - 1))
        self._backoff[order.symbol] = _Backoff(failures, self._clock() + timedelta(seconds=delay))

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
        status = "FILLED" if swap.qty == order.qty else "EXPIRED"  # sisa exit tidak terisi
        return self._update(placed, status=status, filled_qty=swap.qty)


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


def _raw_price(order: OrderRequest, swap: SwapQuote, qty: Decimal | None = None) -> Decimal:
    value = swap.in_amount if order.side == "buy" else swap.out_amount
    return value / (qty or order.qty)


def _pct(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")).normalize(), "f")
