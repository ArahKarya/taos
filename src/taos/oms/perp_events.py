"""Terapkan event perps dari venue ke journal (F6): funding dan likuidasi.

Event ini bukan fill order TAOS, jadi tidak lewat `apply_fill`. Funding menggeser PnL terealisasi
posisi; likuidasi meratakan posisi di harga likuidasi (dicatat sebagai penutupan trade). Idempoten:
event dengan id yang sama hanya diterapkan sekali.
"""

import logging
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.oms.journal import OmsJournal
from taos.venues.base import PerpEvent, PerpVenue, VenueError

_log = logging.getLogger("taos.oms")
LOOKBACK = timedelta(hours=2)
_ZERO = Decimal(0)


def fetch_perp_events(journal: OmsJournal, venue: object, venue_name: str) -> list[PerpEvent]:
    """Event venue sejak event terakhir tercatat; diterapkan berurutan bersama fill (review
    #110, M1: funding sebelum penutupan, likuidasi sebelum entry baru)."""
    if not isinstance(venue, PerpVenue):
        return []
    last = journal.last_perp_event_at(venue_name)
    since = (last - LOOKBACK) if last else datetime.fromtimestamp(0, tz=UTC)
    try:
        return list(venue.fetch_perp_events(since))
    except VenueError as exc:
        _log.warning("fetching perp events failed: %s", exc)
        return []


def apply_perp_event(journal: OmsJournal, event: PerpEvent) -> bool:
    with journal.transaction() as conn:
        if not journal.record_perp_event(conn, event):
            return False
        _apply(journal, conn, event)
    return True


def _apply(journal: OmsJournal, conn: sqlite3.Connection, event: PerpEvent) -> None:
    position = journal.position(event.venue, event.symbol)
    if position is None or position.qty == 0:
        return
    stop_id = journal.stop_order_id(event.venue, event.symbol)
    if event.kind == "funding":
        updated = replace(position, realized_pnl=position.realized_pnl + event.amount)
        journal.save_position(conn, updated, stop_order_id=stop_id)
        return
    if event.qty != position.qty:
        # Likuidasi posisi lain (urutan tak terduga): jangan ratakan posisi yang salah;
        # rekonsiliasi akan menandai selisihnya.
        _log.error("liquidation of %s qty %s does not match the journal position %s",
                   event.symbol, event.qty, position.qty)  # fmt: skip
        return
    pnl = (event.price - position.avg_entry) * position.qty
    _log.error("%s position %s liquidated at %s (pnl %s)", event.symbol, position.qty,
               event.price, pnl)  # fmt: skip
    flat = replace(
        position, qty=_ZERO, avg_entry=_ZERO,
        realized_pnl=position.realized_pnl + pnl, stop_price=None, stop_mode=None,
        strategy_id=None, leverage=None, liquidation_price=None,
    )  # fmt: skip
    journal.track_trade(conn, position, flat, order_id="", at=event.at)
    journal.save_position(conn, flat, stop_order_id=None)
