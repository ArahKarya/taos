"""Bukukan fee jaringan transaksi on-chain yang mendarat GAGAL (B56) ke journal OMS.

Fee ini bukan fill order, jadi tidak lewat `apply_fill` (pola sama dengan `perp_events`): fee
mengurangi PnL terealisasi posisi (venue, simbol) order itu, tanpa mengubah qty, harga rata-rata,
atau stop. Dari sana fee ikut `realized_total` -> ekuitas live (B23) -> R15/R16 dan kill switch
`enforce_loss_limits`, snapshot `pnl_snapshots`, dan `taos report` (kurva ekuitas + total fee).

Idempoten: satu baris `tx_fees` per (venue, tx_id); pembukuan hanya lewat UPDATE bersyarat
`booked_at IS NULL` di transaksi yang sama dengan perubahan posisi, jadi satu signature dibukukan
tepat sekali lintas sinkron, restart, dan `taos dex resolve`.

Fee tanpa nilai (lamport belum terbaca/final, atau harga native tidak ada) dicatat TERTUNDA,
tidak pernah dianggap nol diam-diam. Selama ada yang tertunda, `RiskSnapshot.pending_tx_fees`
(diisi `SnapshotBuilder` dari `pending_tx_fees`) membuat R5 menolak order PEMBUKA venue itu dengan
alasan "unbooked transaction fee pending". Valuasi, snapshot PnL, kill switch R15/R16, dan order
pengurang risiko tidak terpengaruh (review H1a: fee kecil tidak boleh mematikan proteksi rugi).
Venue ditanya ulang mulai dari fee tertunda tertua tiap sinkron (`Oms.sync`: rekonsiliasi 60 s,
atau lebih cepat bila ada posisi/order aktif) sampai nilainya ada; venue memperingatkan operator
bila terlalu lama. Satu-satunya jalan lain: `waive_tx_fee` (`taos dex waive-fee`, operator, CLI
saja) yang membukukan 0 lewat UPDATE bersyarat yang sama dan mencatat jejak audit.
"""

import logging
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.domain.types import Position
from taos.journal.decimal_codec import to_db
from taos.oms.journal import OmsJournal
from taos.venues.base import TxFeeEvent, TxFeeVenue, VenueError

_log = logging.getLogger("taos.oms")
LOOKBACK = timedelta(hours=2)
_ZERO = Decimal(0)
_EPOCH = datetime.fromtimestamp(0, tz=UTC)


def fetch_tx_fees(journal: OmsJournal, venue: object, venue_name: str) -> list[TxFeeEvent]:
    """Event fee venue sejak fee tertunda tertua (atau fee terakhir - LOOKBACK)."""
    if not isinstance(venue, TxFeeVenue):
        return []
    try:
        return list(venue.fetch_tx_fees(_since(journal.connection, venue_name)))
    except VenueError as exc:
        _log.warning("fetching failed-transaction fees failed: %s", exc)
        return []


def apply_tx_fee(journal: OmsJournal, event: TxFeeEvent, *, now: datetime) -> bool:
    """Catat event; True hanya bila fee dibukukan oleh panggilan ini."""
    if event.amount is not None and event.amount < 0:
        _log.error("refusing negative network fee %s for %s", event.amount, event.tx_id)
        return False
    record = journal.order_by_client_id(event.client_order_id)
    stamp = now.astimezone(UTC).isoformat()
    with journal.transaction() as conn:
        if _insert(conn, event, None if record is None else record.id, stamp):
            _log_new(event)
        if event.amount is None or event.native_units is None:
            return False
        if not _mark_booked(conn, event, stamp):
            return False
        if event.amount > 0:  # fee 0 (fee payer lain) hanya menutup baris tertunda (review H2)
            _charge(journal, conn, event, event.amount)
    _log.warning("%s: network fee %s of failed transaction %s booked to %s realized PnL",
                 event.venue, event.amount, event.tx_id, event.symbol)  # fmt: skip
    return True


def pending_tx_fees(conn: sqlite3.Connection, venue: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM tx_fees WHERE venue = ? AND booked_at IS NULL", (venue,)
    ).fetchone()
    return int(row[0])


class TxFeeWaiverError(ValueError):
    """Pembebasan fee ditolak; tidak ada yang ditulis."""


def waive_tx_fee(  # noqa: PLR0913 - keyword-only selain identitas fee
    journal: OmsJournal, venue: str, tx_id: str, *, actor: str, reason: str, now: datetime
) -> str:
    """Operator membukukan fee TERTUNDA sebagai 0 (meta tidak akan pernah terbaca). Idempoten:
    "waived", atau "already waived" bila sudah pernah; selain itu `TxFeeWaiverError`."""
    if not reason.strip():
        raise TxFeeWaiverError("a waiver needs a non-empty --reason")
    stamp = now.astimezone(UTC).isoformat()
    with journal.transaction() as conn:
        if _waived(conn, venue, tx_id):
            return "already waived"
        row = conn.execute(
            "SELECT symbol, native_asset, at FROM tx_fees WHERE venue = ? AND tx_id = ?"
            " AND booked_at IS NULL", (venue, tx_id),
        ).fetchone()  # fmt: skip
        if row is None:
            raise TxFeeWaiverError(f"fee of {tx_id} on {venue} is not pending")
        zero = TxFeeEvent(venue, tx_id, "", str(row[0]), 0, str(row[1]), _ZERO,
                          datetime.fromisoformat(str(row[2])))  # fmt: skip
        if not _mark_booked(conn, zero, stamp):  # pragma: no cover - dijaga lock + SELECT di atas
            raise TxFeeWaiverError(f"fee of {tx_id} on {venue} is not pending")
        conn.execute(
            "INSERT INTO tx_fee_waivers (venue, tx_id, actor, reason, at) VALUES (?, ?, ?, ?, ?)",
            (venue, tx_id, actor, reason.strip(), stamp),
        )
    _log.warning("%s: network fee of %s waived (booked 0) by %s: %s", venue, tx_id, actor, reason)
    return "waived"


def _waived(conn: sqlite3.Connection, venue: str, tx_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM tx_fee_waivers WHERE venue = ? AND tx_id = ?", (venue, tx_id)
    ).fetchone()
    return row is not None


def _since(conn: sqlite3.Connection, venue: str) -> datetime:
    pending = conn.execute(
        "SELECT MIN(at) FROM tx_fees WHERE venue = ? AND booked_at IS NULL", (venue,)
    ).fetchone()[0]
    if pending is not None:
        return datetime.fromisoformat(pending)
    last = conn.execute("SELECT MAX(at) FROM tx_fees WHERE venue = ?", (venue,)).fetchone()[0]
    return datetime.fromisoformat(last) - LOOKBACK if last is not None else _EPOCH


def _insert(conn: sqlite3.Connection, event: TxFeeEvent, order_id: str | None, now: str) -> bool:
    cursor = conn.execute(
        "INSERT OR IGNORE INTO tx_fees (venue, tx_id, order_id, symbol, native_units,"
        " native_asset, amount, at, recorded_at) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
        (event.venue, event.tx_id, order_id, event.symbol, _units(event), event.native_asset,
         event.at.astimezone(UTC).isoformat(), now),
    )  # fmt: skip
    return cursor.rowcount == 1


def _mark_booked(conn: sqlite3.Connection, event: TxFeeEvent, now: str) -> bool:
    """Satu-satunya jalan ke pembukuan: hanya baris yang belum dibukukan (idempotensi)."""
    assert event.amount is not None  # noqa: S101 - dicek pemanggil
    cursor = conn.execute(
        "UPDATE tx_fees SET native_units = ?, amount = ?, booked_at = ? WHERE venue = ?"
        " AND tx_id = ? AND booked_at IS NULL",
        (_units(event), to_db(event.amount), now, event.venue, event.tx_id),
    )
    return cursor.rowcount == 1


def _charge(journal: OmsJournal, conn: sqlite3.Connection, event: TxFeeEvent, fee: Decimal) -> None:
    position = journal.position(event.venue, event.symbol)
    current = position or Position(event.venue, event.symbol, _ZERO, _ZERO)
    stop_id = journal.stop_order_id(event.venue, event.symbol)
    updated = replace(current, realized_pnl=current.realized_pnl - fee)
    journal.save_position(conn, updated, stop_order_id=stop_id if updated.qty != 0 else None)


def _units(event: TxFeeEvent) -> str | None:
    return None if event.native_units is None else str(event.native_units)


def _log_new(event: TxFeeEvent) -> None:
    if event.amount is None or event.native_units is None:
        what = "unread" if event.native_units is None else "not priced yet"
        _log.warning("%s: network fee of failed transaction %s is %s; opening orders are blocked"
                     " (R5) until it is booked or waived", event.venue, event.tx_id,
                     what)  # fmt: skip
