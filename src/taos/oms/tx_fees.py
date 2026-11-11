"""Bukukan fee jaringan transaksi on-chain yang mendarat GAGAL (B56) ke journal OMS.

Fee ini bukan fill order, jadi tidak lewat `apply_fill` (pola sama dengan `perp_events`): fee
mengurangi PnL terealisasi posisi (venue, simbol) order itu, tanpa mengubah qty, harga rata-rata,
atau stop. Dari sana fee ikut `realized_total` -> ekuitas live (B23) -> R15/R16 dan kill switch
`enforce_loss_limits`, snapshot `pnl_snapshots`, dan `taos report` (kurva ekuitas + total fee).

Idempoten: satu baris `tx_fees` per (venue, tx_id); pembukuan hanya lewat UPDATE bersyarat
`booked_at IS NULL` di transaksi yang sama dengan perubahan posisi, jadi satu signature dibukukan
tepat sekali lintas sinkron, restart, dan `taos dex resolve`.

Fee tanpa nilai (lamport belum terbaca, atau harga native tidak ada) dicatat TERTUNDA, tidak
pernah dianggap nol: selama ada yang tertunda, ekuitas venue "tidak lengkap" (`has_pending`),
sehingga order pembuka ditolak R15/R16 dan snapshot PnL dilewati, sedangkan order pengurang risiko
tetap jalan. Venue ditanya ulang mulai dari fee tertunda tertua sampai nilainya ada.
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
        _charge(journal, conn, event, event.amount)
    _log.warning("%s: network fee %s of failed transaction %s booked to %s realized PnL",
                 event.venue, event.amount, event.tx_id, event.symbol)  # fmt: skip
    return True


def pending_tx_fees(conn: sqlite3.Connection, venue: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM tx_fees WHERE venue = ? AND booked_at IS NULL", (venue,)
    ).fetchone()
    return int(row[0])


def has_pending(conn: sqlite3.Connection, venue: str) -> bool:
    return pending_tx_fees(conn, venue) > 0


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
                     " until it is booked", event.venue, event.tx_id, what)  # fmt: skip
