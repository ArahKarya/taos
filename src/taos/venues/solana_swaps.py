"""Penyimpanan swap venue Solana live (F7-3, #130): satu baris per `client_order_id`.

Baris `pending` ditulis SEBELUM transaksi dikirim (signature, blockhash, lastValidBlockHeight),
sehingga setelah crash/restart venue melanjutkan konfirmasi signature yang sama dan tidak pernah
membangun swap kedua untuk order itu. Penolakan juga dicatat: panggilan ulang dengan id sama
mendapat jawaban yang sama, bukan swap baru.

Baris `failed` menyimpan fee jaringan yang tetap terbakar: lamport dari meta transaksi
(`fee_lamports`, migrasi 0011; NULL = belum terbaca) dan nilainya dalam SOL (`failed_fee`, kolom
fee/fee_asset dengan filled_qty NULL). Venue melaporkannya ke OMS sebagai `TxFeeEvent` (B56) dan
OMS membukukannya ke PnL; baris FAILED dari sebelum migrasi 0011 (`fee_tracked` = 0) tidak
dilaporkan. Kolom `finality` (migrasi 0009) mencatat cek ulang fill di commitment finalized.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal, cast

from taos.domain.types import Side
from taos.journal.decimal_codec import from_db, from_db_optional, to_db, to_db_optional

SwapStatus = Literal["pending", "confirmed", "failed", "expired", "rejected"]
Finality = Literal["unchecked", "finalized", "suspect", "unverified", "legacy"]
_COLUMNS = (
    "venue, client_order_id, symbol, side, qty, input_mint, output_mint, in_units,"
    " min_out_units, signature, blockhash, last_valid_block_height, status, reason, filled_qty,"
    " price, fee, fee_asset, slot, created_at, settled_at, finality, finality_misses,"
    " finality_alerted, fee_lamports, fee_tracked, fee_alerted"
)


@dataclass(frozen=True)
class SwapOrder:
    """Order yang direncanakan venue: arah, jumlah on-chain, dan batas minimum dari quote."""

    client_order_id: str
    symbol: str
    side: Side
    qty: Decimal
    input_mint: str
    output_mint: str
    in_units: int
    min_out_units: int


@dataclass(frozen=True)
class SwapFill:
    qty: Decimal  # BASE yang benar-benar berpindah (dari saldo transaksi)
    price: Decimal  # QUOTE per BASE
    fee: Decimal
    fee_asset: str
    slot: int


@dataclass(frozen=True)
class SwapFee:
    """Fee jaringan transaksi FAILED: terbayar walau swap tidak terjadi."""

    amount: Decimal
    asset: str


@dataclass(frozen=True)
class SwapRow:
    venue: str
    order: SwapOrder
    status: SwapStatus
    reason: str
    signature: str | None
    blockhash: str | None
    last_valid_block_height: int | None
    fill: SwapFill | None
    created_at: datetime
    settled_at: datetime | None
    failed_fee: SwapFee | None = None
    finality: Finality = "unchecked"
    finality_misses: int = 0
    finality_alerted: bool = False
    fee_lamports: int | None = None  # FAILED: fee dari meta transaksi; None = belum terbaca
    fee_tracked: bool = True  # False = FAILED sebelum migrasi 0011, tidak dilaporkan ke OMS
    fee_alerted: bool = False  # peringatan "fee tertunda terlalu lama" sudah terkirim

    @property
    def client_order_id(self) -> str:
        return self.order.client_order_id


class SwapStore:
    def __init__(
        self, connection: sqlite3.Connection, venue: str, *, clock: Callable[[], datetime]
    ) -> None:
        self._conn = connection
        self._venue = venue
        self._clock = clock

    def get(self, client_order_id: str) -> SwapRow | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM solana_swaps WHERE venue = ? AND client_order_id = ?",  # noqa: S608
            (self._venue, client_order_id),
        ).fetchone()
        return None if row is None else _row(row)

    def recent(self, limit: int = 50) -> tuple[SwapRow, ...]:
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM solana_swaps WHERE venue = ?"  # noqa: S608
            " ORDER BY created_at DESC LIMIT ?",
            (self._venue, limit),
        ).fetchall()
        return tuple(_row(r) for r in rows)

    def with_status(self, status: SwapStatus) -> tuple[SwapRow, ...]:
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM solana_swaps WHERE venue = ? AND status = ?"  # noqa: S608
            " ORDER BY created_at",
            (self._venue, status),
        ).fetchall()
        return tuple(_row(r) for r in rows)

    def confirmed_since(self, since: datetime) -> tuple[SwapRow, ...]:
        return tuple(
            r for r in self.with_status("confirmed") if r.settled_at and r.settled_at >= since
        )

    def finality_candidates(self, limit: int, max_misses: int = 5) -> tuple[SwapRow, ...]:
        """Fill yang masih perlu dicek di finalized, terlama dulu, paling banyak `limit`: belum
        diputuskan, atau suspect yang masih dicek ulang / peringatannya belum terkirim."""
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM solana_swaps WHERE venue = ? AND status = 'confirmed'"  # noqa: S608
            " AND (finality = 'unchecked' OR (finality = 'suspect' AND (finality_misses < ?"
            " OR finality_alerted = 0))) ORDER BY settled_at, created_at LIMIT ?",
            (self._venue, max_misses, limit),
        ).fetchall()
        return tuple(_row(r) for r in rows)

    def failed_since(self, since: datetime) -> tuple[SwapRow, ...]:
        """Swap FAILED yang dilaporkan ke OMS (B56): selesai sejak `since`, terlama dulu."""
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM solana_swaps s WHERE venue = ? AND status = 'failed'"  # noqa: S608
            " AND fee_tracked = 1 AND settled_at >= ? AND NOT EXISTS (SELECT 1 FROM tx_fees t"
            " WHERE t.venue = s.venue AND t.tx_id = s.signature AND t.booked_at IS NOT NULL)"
            " ORDER BY settled_at, created_at",
            (self._venue, since.astimezone(UTC).isoformat()),
        ).fetchall()
        return tuple(_row(r) for r in rows)

    def mark_fee_alerted(self, row: SwapRow) -> SwapRow:
        self._conn.execute(
            "UPDATE solana_swaps SET fee_alerted = 1 WHERE venue = ? AND client_order_id = ?",
            (self._venue, row.client_order_id),
        )
        return replace(row, fee_alerted=True)

    def set_fee_lamports(self, row: SwapRow, lamports: int, fee: SwapFee) -> SwapRow:
        """Fee FAILED yang baru terbaca belakangan; hanya bila belum pernah tercatat."""
        self._conn.execute(
            "UPDATE solana_swaps SET fee_lamports = ?, fee = ?, fee_asset = ? WHERE venue = ?"
            " AND client_order_id = ? AND status = 'failed' AND fee_lamports IS NULL",
            (lamports, to_db(fee.amount), fee.asset, self._venue, row.client_order_id),
        )
        return replace(row, fee_lamports=lamports, failed_fee=fee)

    def unbooked_failed_fees(self) -> tuple[dict[str, Decimal], int]:
        """Fee FAILED yang BELUM dibukukan OMS (tabel `tx_fees`): (total per aset, jumlah baris
        TERLACAK yang lamport-nya belum terbaca). Total termasuk baris sebelum migrasi 0011;
        hitungan tidak (baris itu tidak pernah dilaporkan, jadi tidak menahan order)."""
        rows = self._conn.execute(
            "SELECT s.fee, s.fee_asset, s.fee_tracked FROM solana_swaps s LEFT JOIN tx_fees t"
            " ON t.venue = s.venue AND t.tx_id = s.signature WHERE s.venue = ?"
            " AND s.status = 'failed' AND t.booked_at IS NULL",
            (self._venue,),
        ).fetchall()
        totals: dict[str, Decimal] = {}
        unread = 0
        for fee, asset, tracked in rows:
            if fee is None:
                unread += 1 if tracked else 0
                continue
            totals[str(asset)] = totals.get(str(asset), Decimal(0)) + from_db(str(fee))
        return totals, unread

    def failed_fees(self) -> dict[str, Decimal]:
        """Total fee swap FAILED per aset (terbakar; dibukukan OMS lewat `TxFeeEvent`, B56)."""
        totals: dict[str, Decimal] = {}
        for row in self.with_status("failed"):
            if row.failed_fee is not None:
                fee = row.failed_fee
                totals[fee.asset] = totals.get(fee.asset, Decimal(0)) + fee.amount
        return totals

    def note(self, row: SwapRow, reason: str) -> SwapRow:
        """Alasan sementara swap yang masih pending (mis. penolakan kirim), tanpa menyelesaikan."""
        self._conn.execute(
            "UPDATE solana_swaps SET reason = ? WHERE venue = ? AND client_order_id = ?"
            " AND status = 'pending'",
            (reason, self._venue, row.client_order_id),
        )
        return replace(row, reason=reason)

    def mark_finality(
        self, row: SwapRow, finality: Finality, note: str = "", *, misses: int | None = None
    ) -> SwapRow:
        """Simpan hasil cek finalized. Catatan baru ditambahkan ke `reason` (sekali per isi)."""
        fresh = note and f"finality: {note}" not in row.reason
        reason = f"{row.reason}; finality: {note}".lstrip("; ") if fresh else row.reason
        count = row.finality_misses if misses is None else misses
        self._conn.execute(
            "UPDATE solana_swaps SET finality = ?, reason = ?, finality_misses = ? WHERE venue = ?"
            " AND client_order_id = ? AND status = 'confirmed'",
            (finality, reason, count, self._venue, row.client_order_id),
        )
        return replace(row, finality=finality, reason=reason, finality_misses=count)

    def mark_alerted(self, row: SwapRow) -> SwapRow:
        self._conn.execute(
            "UPDATE solana_swaps SET finality_alerted = 1 WHERE venue = ? AND client_order_id = ?",
            (self._venue, row.client_order_id),
        )
        return replace(row, finality_alerted=True)

    def insert_rejected(self, order: SwapOrder, reason: str) -> SwapRow:
        return self._insert(order, "rejected", reason)

    def insert_pending(
        self, order: SwapOrder, *, signature: str, blockhash: str, last_valid_block_height: int
    ) -> SwapRow:
        return self._insert(order, "pending", "", signature=signature, blockhash=blockhash,
                            last_valid=last_valid_block_height)  # fmt: skip

    def finish(  # noqa: PLR0913 - keyword-only, satu argumen per kolom hasil
        self,
        row: SwapRow,
        status: SwapStatus,
        *,
        reason: str = "",
        fill: SwapFill | None = None,
        fee: SwapFee | None = None,
        fee_lamports: int | None = None,
    ) -> SwapRow:
        settled = self._clock()
        if fill is not None:
            fee = SwapFee(fill.fee, fill.fee_asset)
        lamports = fee_lamports if status == "failed" else None
        self._conn.execute(
            "UPDATE solana_swaps SET status = ?, reason = ?, filled_qty = ?, price = ?, fee = ?,"
            " fee_asset = ?, slot = ?, settled_at = ?, fee_lamports = ? WHERE venue = ?"
            " AND client_order_id = ? AND status = 'pending'",
            (status, reason, to_db_optional(fill.qty if fill else None),
             to_db_optional(fill.price if fill else None),
             to_db_optional(fee.amount if fee else None), fee.asset if fee else None,
             fill.slot if fill else None, settled.isoformat(), lamports, self._venue,
             row.client_order_id),
        )  # fmt: skip
        failed_fee = fee if fill is None else None
        return replace(row, status=status, reason=reason, fill=fill, settled_at=settled,
                       failed_fee=failed_fee, fee_lamports=lamports)  # fmt: skip

    def _insert(  # noqa: PLR0913 - satu argumen per kolom identitas transaksi
        self,
        order: SwapOrder,
        status: SwapStatus,
        reason: str,
        *,
        signature: str | None = None,
        blockhash: str | None = None,
        last_valid: int | None = None,
    ) -> SwapRow:
        created = self._clock()
        self._conn.execute(
            "INSERT INTO solana_swaps (venue, client_order_id, symbol, side, qty, input_mint,"
            " output_mint, in_units, min_out_units, signature, blockhash,"
            " last_valid_block_height, status, reason, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._venue, order.client_order_id, order.symbol, order.side, to_db(order.qty),
             order.input_mint, order.output_mint, str(order.in_units), str(order.min_out_units),
             signature, blockhash, last_valid, status, reason, created.isoformat()),
        )  # fmt: skip
        return SwapRow(self._venue, order, status, reason, signature, blockhash, last_valid,
                       None, created, None)  # fmt: skip


def _row(row: tuple[object, ...]) -> SwapRow:
    (venue, cid, symbol, side, qty, input_mint, output_mint, in_units, min_out, signature,
     blockhash, last_valid, status, reason, filled, price, fee, fee_asset, slot, created,
     settled, finality, misses, alerted, lamports, tracked, fee_alerted) = row  # fmt: skip
    order = SwapOrder(str(cid), str(symbol), cast("Side", side), from_db(str(qty)),
                      str(input_mint), str(output_mint), int(str(in_units)),
                      int(str(min_out)))  # fmt: skip
    fill_qty = from_db_optional(cast("str | None", filled))
    fill, failed_fee = None, None
    if fill_qty is not None:
        fill = SwapFill(fill_qty, from_db(str(price)), from_db(str(fee)), str(fee_asset),
                        int(cast("int", slot)))  # fmt: skip
    elif fee is not None:
        failed_fee = SwapFee(from_db(str(fee)), str(fee_asset))
    return SwapRow(
        venue=str(venue), order=order, status=cast("SwapStatus", status), reason=str(reason),
        signature=cast("str | None", signature), blockhash=cast("str | None", blockhash),
        last_valid_block_height=cast("int | None", last_valid), fill=fill,
        created_at=datetime.fromisoformat(str(created)),
        settled_at=datetime.fromisoformat(str(settled)) if settled else None,
        failed_fee=failed_fee, finality=cast("Finality", finality),
        finality_misses=int(cast("int", misses)), finality_alerted=bool(alerted),
        fee_lamports=cast("int | None", lamports), fee_tracked=bool(tracked),
        fee_alerted=bool(fee_alerted),
    )  # fmt: skip
