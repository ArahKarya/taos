"""Fee jaringan swap Solana yang mendarat GAGAL -> `TxFeeEvent` untuk OMS (B56).

Transaksi yang mendarat dengan `meta.err` (mis. slippage terlampaui) tidak memindahkan token,
tetapi fee dasar + prioritas tetap terbayar oleh fee payer. Angkanya selalu `meta.fee` transaksi
itu (lamport), dibaca di commitment `finalized` (FAILED di `confirmed` bisa saja berada di fork
yang dibuang: sampai final, fee tertunda), tidak pernah perkiraan. Fee payer selain wallet = 0
(tetap dilaporkan 0 agar baris tertunda ditutup). Di luar 0..`MAX_FEE_LAMPORTS` = jawaban RPC
yang tidak masuk akal: tidak disimpan, tidak dibukukan, operator diberi tahu.

Nilai dalam token quote simbol memakai sumber harga yang sama dengan fill sukses, tetapi HANYA
dari cache (berjalan di bawah lock OMS, tanpa jaringan):
- quote = SOL: lamport itu sendiri;
- base = SOL: quote Jupiter ter-cache simbol itu (`cached_quote`), seperti fee SOL fill sukses
  yang dinilai OMS di harga fill (harga Jupiter);
- base lain: harga SOL acuan ter-cache (`cached_sol_price`, dihangatkan jalur feed), seperti
  konversi fee fill sukses (`SolanaDexVenue._fee`).
Dibulatkan ke atas ke unit token quote. Harga tidak ada / basi / <= 0: `amount` None. Meta belum
terbaca: `native_units` None, dibaca ulang tiap sinkron (paling banyak `READ_BATCH` baris; error
transient menghentikan batch, kecuali baris yang sudah gagal `READ_SKIP_AFTER` kali beruntun:
baris itu dilewati agar baris yang lebih baru tetap terbaca). Fee tertunda lebih lama dari
`pending_alert_after` memicu satu peringatan operator per signature (penanda di tabel).
OMS mencatat event tanpa nilai sebagai tertunda, tidak pernah sebagai nol.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Protocol

from taos.domain.onchain import NATIVE_SOL_MINT, Token, from_units
from taos.domain.types import PriceQuote
from taos.venues.base import TxFeeEvent, VenueError
from taos.venues.solana_codec import SOL_DECIMALS
from taos.venues.solana_fills import TxBalanceChanges, fills_from_transaction
from taos.venues.solana_rpc import Commitment
from taos.venues.solana_swaps import SwapFee, SwapRow, SwapStore

_log = logging.getLogger("taos.venues.solana")
READ_BATCH = 5
READ_SKIP_AFTER = 3  # kegagalan baca beruntun sebelum sebuah baris dilewati di sinkron itu
# Batas atas fee swap yang masuk akal: fee dasar 5000 lamport per tanda tangan + fee prioritas
# yang dibatasi config (`priority_fee_lamports`, default 50 000; satu swap Jupiter biasanya
# ~5-100 ribu lamport total). 0,05 SOL = 1000x default prioritas: lega untuk prioritas tinggi
# yang dikonfigurasi operator, sedangkan angka di atasnya hanya mungkin dari respons RPC yang
# rusak atau tidak jujur, yang tidak boleh masuk PnL (atau melewati INTEGER SQLite).
MAX_FEE_LAMPORTS = 50_000_000
FINALIZED: Commitment = "finalized"
DEFAULT_PENDING_ALERT = timedelta(minutes=10)
Json = dict[str, object]
Alert = Callable[[str, str], None]


class FeePriceSource(Protocol):
    def pair(self, symbol: str) -> tuple[Token, Token]: ...

    def cached_quote(self, symbol: str) -> PriceQuote | None: ...

    def cached_sol_price(self) -> Decimal | None: ...


class TxReader(Protocol):
    def get_transaction(
        self, signature: str, commitment: Commitment | None = None
    ) -> Json | None: ...


class ImplausibleFeeError(VenueError):
    """`meta.fee` di luar 0..MAX_FEE_LAMPORTS: tidak pernah disimpan atau dibukukan."""

    def __init__(self, lamports: int) -> None:
        super().__init__(f"implausible network fee {lamports} lamports (allowed 0.."
                         f"{MAX_FEE_LAMPORTS})", transient=False)  # fmt: skip


def owner_fee_lamports(changes: TxBalanceChanges) -> int:
    """Fee yang benar-benar dibayar wallet (0 bila fee payer pihak lain), dalam batas."""
    if not 0 <= changes.fee_lamports <= MAX_FEE_LAMPORTS:
        raise ImplausibleFeeError(changes.fee_lamports)
    return changes.fee_lamports if changes.fee_payer_is_owner else 0


def read_fee_lamports(
    rpc: TxReader, wallet: str, row: SwapRow, commitment: Commitment = FINALIZED
) -> int:
    """Fee transaksi FAILED dari meta-nya di `commitment`. Belum terlihat = `VenueError`
    transient (belum final, atau tidak pernah final bila jatuh di fork)."""
    signature = row.signature
    if signature is None:
        raise VenueError(f"swap {row.client_order_id} was never sent", transient=False)
    tx = rpc.get_transaction(signature, commitment)
    if tx is None:
        raise VenueError(f"transaction not visible at {commitment} yet", transient=True)
    mints = (row.order.input_mint, row.order.output_mint)
    return owner_fee_lamports(fills_from_transaction(tx, wallet, mints, signature=signature))


def fee_value(source: FeePriceSource, symbol: str, lamports: int) -> Decimal | None:
    """Nilai fee dalam token quote `symbol` dari cache (lihat docstring modul); None = tanpa
    harga yang sah."""
    if lamports == 0:
        return Decimal(0)
    base, quote = source.pair(symbol)
    try:
        price = _native_price(source, symbol, base, quote)
    except Exception as exc:
        _log.warning("SOL price for the failed-swap fee of %s unavailable: %s", symbol, exc)
        return None
    if price is None or price <= 0:
        return None
    sol = from_units(lamports, SOL_DECIMALS)
    return (sol * price).quantize(quote.step, rounding=ROUND_CEILING)


def _native_price(source: FeePriceSource, symbol: str, base: Token, quote: Token) -> Decimal | None:
    if quote.mint == NATIVE_SOL_MINT:
        return Decimal(1)
    if base.mint == NATIVE_SOL_MINT:
        cached = source.cached_quote(symbol)
        return None if cached is None else cached.mid
    return source.cached_sol_price()


class FailedFeeReporter:
    """`SolanaDexVenue.fetch_tx_fees`: baris FAILED -> event (dibaca ulang bila perlu)."""

    def __init__(  # noqa: PLR0913 - keyword-only, bagian-bagian venue
        self,
        venue: str,
        *,
        store: SwapStore,
        rpc: TxReader,
        source: FeePriceSource,
        wallet: Callable[[], str],
        sol_symbol: Callable[[], str],
        clock: Callable[[], datetime],
        alert: Alert,
        pending_alert_after: timedelta = DEFAULT_PENDING_ALERT,
    ) -> None:
        self._venue, self._store, self._rpc = venue, store, rpc
        self._source, self._wallet, self._sol_symbol = source, wallet, sol_symbol
        self._clock, self._alert, self._alert_after = clock, alert, pending_alert_after
        self._misses: dict[str, int] = {}

    def events(self, since: datetime) -> tuple[TxFeeEvent, ...]:
        found: list[TxFeeEvent] = []
        for row in self._read_missing(self._store.failed_since(since)):
            event = self._event(row)
            if event is not None:
                found.append(event)
                if event.amount is None:
                    self._alert_if_stale(row)
        return tuple(found)

    def stored_fee(self, lamports: int) -> SwapFee:
        return SwapFee(from_units(lamports, SOL_DECIMALS), self._sol_symbol())

    def _read_missing(self, rows: tuple[SwapRow, ...]) -> list[SwapRow]:
        result: list[SwapRow] = []
        budget = READ_BATCH
        for row in rows:
            current = row
            if row.fee_lamports is None and budget > 0:
                budget -= 1
                current, stop = self._read(row)
                budget = 0 if stop else budget
            result.append(current)
        return result

    def _read(self, row: SwapRow) -> tuple[SwapRow, bool]:
        """(baris, berhenti?) — error transient menghentikan batch, kecuali baris ini sudah gagal
        `READ_SKIP_AFTER` kali beruntun (masalahnya di baris itu, bukan RPC: lewati saja)."""
        key = row.signature or row.client_order_id
        try:
            lamports = read_fee_lamports(self._rpc, self._wallet(), row)
        except VenueError as exc:
            misses = self._misses[key] = self._misses.get(key, 0) + 1
            _log.warning("fee of failed swap %s (%s) still unread (%d): %s", row.client_order_id,
                         row.signature, misses, exc)  # fmt: skip
            if isinstance(exc, ImplausibleFeeError):
                self._alert(f"implausible-fee:{key}", (
                    f"{self._venue}: failed swap {row.client_order_id} ({row.signature}) reports"
                    f" an {exc}; the fee is NOT booked and opening orders stay blocked. Check the"
                    " transaction and the RPC, then `taos dex waive-fee` if it cannot be read"
                ))  # fmt: skip
            return row, exc.transient and misses < READ_SKIP_AFTER
        self._misses.pop(key, None)
        return self._store.set_fee_lamports(row, lamports, self.stored_fee(lamports)), False

    def _alert_if_stale(self, row: SwapRow) -> None:
        settled = row.settled_at
        if row.fee_alerted or settled is None or self._clock() - settled < self._alert_after:
            return
        minutes = int((self._clock() - settled).total_seconds() // 60)
        self._alert(f"pending-fee:{row.signature}", (
            f"{self._venue}: the network fee of failed swap {row.client_order_id}"
            f" ({row.signature}) is still pending after {minutes} min (not finalized, unreadable,"
            " or no SOL price); opening orders on this venue are blocked (R5). If it can never"
            f" be read: `taos dex waive-fee {row.signature} --reason ...` (taos run stopped)"
        ))  # fmt: skip
        self._store.mark_fee_alerted(row)

    def _event(self, row: SwapRow) -> TxFeeEvent | None:
        lamports = row.fee_lamports
        if row.signature is None or row.settled_at is None:
            return None
        symbol = row.order.symbol
        amount = None if lamports is None else fee_value(self._source, symbol, lamports)
        return TxFeeEvent(venue=self._venue, tx_id=row.signature,
                          client_order_id=row.client_order_id, symbol=symbol,
                          native_units=lamports, native_asset=self._sol_symbol(),
                          amount=amount, at=row.settled_at)  # fmt: skip
