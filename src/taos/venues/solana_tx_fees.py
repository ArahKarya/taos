"""Fee jaringan swap Solana yang mendarat GAGAL -> `TxFeeEvent` untuk OMS (B56).

Transaksi yang mendarat dengan `meta.err` (mis. slippage terlampaui) tidak memindahkan token,
tetapi fee dasar + prioritas tetap terbayar oleh fee payer. Angkanya selalu `meta.fee` transaksi
itu (lamport), tidak pernah perkiraan; fee payer selain wallet = 0 (wallet tidak membayar).

Nilai dalam token quote simbol memakai sumber harga yang sama dengan fill sukses:
- quote = SOL: lamport itu sendiri;
- base = SOL: harga pasar Jupiter simbol itu (`cached_quote`), seperti fee SOL fill sukses yang
  dinilai OMS di harga fill (harga Jupiter);
- base lain: `sol_price` acuan, seperti konversi fee fill sukses (`SolanaDexVenue._fee`).
Dibulatkan ke atas ke unit token quote. Tanpa harga: event dilaporkan dengan `amount` None; tanpa
meta (getTransaction gagal): `native_units` None dan dibaca ulang tiap sinkron (paling banyak
`READ_BATCH` baris, berhenti di error RPC transient pertama karena berjalan di bawah lock OMS).
OMS mencatat event tanpa nilai sebagai tertunda, tidak pernah sebagai nol.
"""

import logging
from collections.abc import Callable
from datetime import datetime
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
Json = dict[str, object]


class FeePriceSource(Protocol):
    def pair(self, symbol: str) -> tuple[Token, Token]: ...

    def cached_quote(self, symbol: str) -> PriceQuote | None: ...

    def sol_price(self) -> Decimal: ...


class TxReader(Protocol):
    def get_transaction(
        self, signature: str, commitment: Commitment | None = None
    ) -> Json | None: ...


def owner_fee_lamports(changes: TxBalanceChanges) -> int:
    """Fee yang benar-benar dibayar wallet: 0 bila fee payer pihak lain."""
    return changes.fee_lamports if changes.fee_payer_is_owner else 0


def read_fee_lamports(rpc: TxReader, wallet: str, row: SwapRow) -> int:
    """Fee transaksi FAILED dari meta-nya. Belum terbaca = `VenueError` transient."""
    signature = row.signature
    if signature is None:
        raise VenueError(f"swap {row.client_order_id} was never sent", transient=False)
    tx = rpc.get_transaction(signature)
    if tx is None:
        raise VenueError("transaction not readable yet", transient=True)
    mints = (row.order.input_mint, row.order.output_mint)
    return owner_fee_lamports(fills_from_transaction(tx, wallet, mints, signature=signature))


def fee_value(source: FeePriceSource, symbol: str, lamports: int) -> Decimal | None:
    """Nilai fee dalam token quote `symbol` (lihat docstring modul); None = tanpa harga."""
    base, quote = source.pair(symbol)
    sol = from_units(lamports, SOL_DECIMALS)
    try:
        price = _native_price(source, symbol, base, quote)
    except Exception as exc:
        _log.warning("SOL price for the failed-swap fee of %s unavailable: %s", symbol, exc)
        return None
    if price is None:
        return None
    return (sol * price).quantize(quote.step, rounding=ROUND_CEILING)


def _native_price(source: FeePriceSource, symbol: str, base: Token, quote: Token) -> Decimal | None:
    if quote.mint == NATIVE_SOL_MINT:
        return Decimal(1)
    if base.mint == NATIVE_SOL_MINT:
        cached = source.cached_quote(symbol)
        return None if cached is None else cached.mid
    return source.sol_price()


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
    ) -> None:
        self._venue, self._store, self._rpc = venue, store, rpc
        self._source, self._wallet, self._sol_symbol = source, wallet, sol_symbol

    def events(self, since: datetime) -> tuple[TxFeeEvent, ...]:
        rows = self._read_missing(self._store.failed_since(since))
        return tuple(e for row in rows if (e := self._event(row)) is not None)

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
        """(baris, berhenti?) — error transient menghentikan pembacaan sinkron ini."""
        try:
            lamports = read_fee_lamports(self._rpc, self._wallet(), row)
        except VenueError as exc:
            _log.warning("fee of failed swap %s (%s) still unread: %s", row.client_order_id,
                         row.signature, exc)  # fmt: skip
            return row, exc.transient
        return self._store.set_fee_lamports(row, lamports, self.stored_fee(lamports)), False

    def _event(self, row: SwapRow) -> TxFeeEvent | None:
        lamports = row.fee_lamports
        if lamports == 0 or row.signature is None or row.settled_at is None:
            return None  # wallet tidak membayar apa pun
        symbol = row.order.symbol
        amount = None if lamports is None else fee_value(self._source, symbol, lamports)
        return TxFeeEvent(venue=self._venue, tx_id=row.signature,
                          client_order_id=row.client_order_id, symbol=symbol,
                          native_units=lamports, native_asset=self._sol_symbol(),
                          amount=amount, at=row.settled_at)  # fmt: skip
