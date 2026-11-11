"""Event FR-GW-05 dari tabel journal, dibaca dengan kursor rowid (F4-4, #70).

Notifier tidak pernah dipanggil dari jalur trading: ia hanya membaca baris baru yang sudah
dicatat OMS/Risk/guardian. Teks notifikasi hanya berisi data journal (simbol, qty, status,
pemeriksaan) dan tidak pernah memuat rahasia.
"""

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from taos.config.schema import NotifyLevel
from taos.domain.money_format import price_for
from taos.journal.decimal_codec import from_db

Level = Literal["errors", "trades", "all"]
_RANK: dict[str, int] = {"none": 0, "errors": 1, "trades": 2, "all": 3}
BATCH = 200


@dataclass(frozen=True)
class Notice:
    level: Level
    text: str


def wanted(notice: Notice, notify_level: NotifyLevel) -> bool:
    return _RANK[notify_level] >= _RANK[notice.level]


Row = Sequence[object]
Formatter = Callable[[Row], Notice | None]


@dataclass(frozen=True)
class Source:
    """Satu tabel journal: kolom pertama query adalah rowid, parameter tunggalnya kursor."""

    name: str
    table: str
    query: str
    format: Formatter


def _price(price: object, symbol: object) -> object:
    """Harga pasangan IDR dengan pemisah ribuan; lainnya apa adanya dari journal."""
    if not isinstance(price, str) or not isinstance(symbol, str):
        return price
    try:
        return price_for(from_db(price), symbol) or price
    except ValueError:
        return price


def _order_event(row: Row) -> Notice | None:
    _rowid, status, role, venue, symbol, side, qty, filled, price = row
    what = f"{side} {qty} {symbol} on {venue} ({role})"
    if status == "FILLED":
        shown = _price(price, symbol)
        return Notice("trades", f"✅ Filled: {side} {filled} {symbol} @ {shown} ({role})")
    if status == "PARTIALLY_FILLED":
        return Notice("trades", f"◐ Partly filled: {filled} of {what}")
    if status == "SUBMITTED":
        return Notice("all", f"📤 Order sent: {what}")
    if status in {"CANCELLED", "EXPIRED"}:
        return Notice("all", f"Order {str(status).lower()}: {what}")
    if status == "VENUE_REJECTED":
        level: Level = "errors" if role == "protective_stop" else "trades"
        return Notice(level, f"⚠️ Venue rejected order: {what}")
    return None


def _risk_rejection(row: Row) -> Notice:
    _rowid, failed_check, details, symbol, side, qty, origin = row
    detail = _check_detail(str(details), str(failed_check))
    suffix = f": {detail}" if detail else ""
    return Notice(
        "trades", f"🛑 Risk rejected {side} {qty} {symbol} ({origin}) — {failed_check}{suffix}"
    )


def _check_detail(details_json: str, check: str) -> str:
    for item in dicts(details_json):
        if item.get("check") == check:
            return str(item.get("detail") or "")
    return ""


def dicts(raw: str) -> list[dict[str, object]]:
    """Daftar objek JSON dari kolom *_json; isi rusak dianggap kosong (notifikasi best-effort)."""
    try:
        value: object = json.loads(raw)
    except json.JSONDecodeError:
        return []
    items = cast("list[object]", value) if isinstance(value, list) else []
    return [cast("dict[str, object]", i) for i in items if isinstance(i, dict)]


def _kill_event(row: Row) -> Notice:
    _rowid, scope, venue, mode, action, trigger, actor = row
    where = "all venues" if scope == "global" else str(venue)
    if action == "on":
        return Notice(
            "errors", f"🚨 Kill switch ON ({mode}, {where}) — trigger {trigger}, by {actor}"
        )
    return Notice("errors", f"Kill switch off ({where}) by {actor}")


def _guardian_event(row: Row) -> Notice | None:
    _rowid, event, price, symbol, venue = row
    if event == "executed":
        shown = _price(price, symbol)
        return Notice("errors", f"🛡 Stop guardian closed {symbol} on {venue} at {shown}")
    if event == "failed":
        return Notice("errors", f"🚨 Stop guardian FAILED to close {symbol} on {venue}")
    return None


SOURCES: tuple[Source, ...] = (
    Source(
        "order_events",
        "order_events",
        "SELECT e.rowid, e.to_status, o.role, i.venue, i.symbol, i.side, o.qty, o.filled_qty,"
        " o.avg_price FROM order_events e JOIN orders o ON o.id = e.order_id"
        " JOIN order_intents i ON i.id = o.intent_id WHERE e.rowid > ? ORDER BY e.rowid LIMIT ?",
        _order_event,
    ),
    Source(
        "risk_decisions",
        "risk_decisions",
        "SELECT r.rowid, r.failed_check, r.details_json, i.symbol, i.side, i.qty, i.origin"
        " FROM risk_decisions r JOIN order_intents i ON i.id = r.intent_id"
        " WHERE r.rowid > ? AND r.decision = 'rejected' ORDER BY r.rowid LIMIT ?",
        _risk_rejection,
    ),
    Source(
        "kill_switch_events",
        "kill_switch_events",
        "SELECT rowid, scope, venue, mode, action, trigger, actor FROM kill_switch_events"
        " WHERE rowid > ? ORDER BY rowid LIMIT ?",
        _kill_event,
    ),
    Source(
        "guardian_events",
        "guardian_events",
        "SELECT g.rowid, g.event, g.price, p.symbol, p.venue FROM guardian_events g"
        " JOIN positions p ON p.id = g.position_id WHERE g.rowid > ? ORDER BY g.rowid LIMIT ?",
        _guardian_event,
    ),
)


def read_new(conn: sqlite3.Connection, source: Source, cursor: int) -> tuple[list[Notice], int]:
    """Notice dari baris setelah `cursor`, dan kursor baru (rowid terakhir yang dibaca)."""
    rows = conn.execute(source.query, (cursor, BATCH)).fetchall()
    notices = [n for n in (source.format(row) for row in rows) if n is not None]
    last = int(rows[-1][0]) if rows else cursor
    return notices, last


def max_rowid(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f"SELECT COALESCE(MAX(rowid), 0) FROM {table}").fetchone()  # noqa: S608 - nama tabel konstanta
    return int(row[0])
