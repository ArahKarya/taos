"""Penyimpanan swap venue Solana live (F7-3, #130): satu baris per `client_order_id`.

Baris `pending` ditulis SEBELUM transaksi dikirim (signature, blockhash, lastValidBlockHeight),
sehingga setelah crash/restart venue melanjutkan konfirmasi signature yang sama dan tidak pernah
membangun swap kedua untuk order itu. Penolakan juga dicatat: panggilan ulang dengan id sama
mendapat jawaban yang sama, bukan swap baru.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Literal, cast

from taos.domain.types import Side
from taos.journal.decimal_codec import from_db, from_db_optional, to_db, to_db_optional

SwapStatus = Literal["pending", "confirmed", "failed", "expired", "rejected"]
_COLUMNS = (
    "venue, client_order_id, symbol, side, qty, input_mint, output_mint, in_units,"
    " min_out_units, signature, blockhash, last_valid_block_height, status, reason, filled_qty,"
    " price, fee, fee_asset, slot, created_at, settled_at"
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

    def insert_rejected(self, order: SwapOrder, reason: str) -> SwapRow:
        return self._insert(order, "rejected", reason)

    def insert_pending(
        self, order: SwapOrder, *, signature: str, blockhash: str, last_valid_block_height: int
    ) -> SwapRow:
        return self._insert(order, "pending", "", signature=signature, blockhash=blockhash,
                            last_valid=last_valid_block_height)  # fmt: skip

    def finish(
        self, row: SwapRow, status: SwapStatus, *, reason: str = "", fill: SwapFill | None = None
    ) -> SwapRow:
        settled = self._clock()
        self._conn.execute(
            "UPDATE solana_swaps SET status = ?, reason = ?, filled_qty = ?, price = ?, fee = ?,"
            " fee_asset = ?, slot = ?, settled_at = ? WHERE venue = ? AND client_order_id = ?"
            " AND status = 'pending'",
            (status, reason, to_db_optional(fill.qty if fill else None),
             to_db_optional(fill.price if fill else None),
             to_db_optional(fill.fee if fill else None), fill.fee_asset if fill else None,
             fill.slot if fill else None, settled.isoformat(), self._venue,
             row.client_order_id),
        )  # fmt: skip
        return replace(row, status=status, reason=reason, fill=fill, settled_at=settled)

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
     settled) = row  # fmt: skip
    order = SwapOrder(str(cid), str(symbol), cast("Side", side), from_db(str(qty)),
                      str(input_mint), str(output_mint), int(str(in_units)),
                      int(str(min_out)))  # fmt: skip
    fill_qty = from_db_optional(cast("str | None", filled))
    fill = None
    if fill_qty is not None:
        fill = SwapFill(fill_qty, from_db(str(price)), from_db(str(fee)), str(fee_asset),
                        int(cast("int", slot)))  # fmt: skip
    return SwapRow(
        venue=str(venue), order=order, status=cast("SwapStatus", status), reason=str(reason),
        signature=cast("str | None", signature), blockhash=cast("str | None", blockhash),
        last_valid_block_height=cast("int | None", last_valid), fill=fill,
        created_at=datetime.fromisoformat(str(created)),
        settled_at=datetime.fromisoformat(str(settled)) if settled else None,
    )  # fmt: skip
