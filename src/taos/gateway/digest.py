"""Ringkasan harian untuk Telegram (FR-GW-05), dihitung dari journal untuk satu hari WIB."""

import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from taos.domain.money_format import amount, signed_amount
from taos.journal.decimal_codec import from_db
from taos.oms.journal import WIB
from taos.risk.killswitch import KillSwitchStore

_ZERO = Decimal(0)


def wib_day(now: datetime) -> date:
    return (now + WIB).date()


def day_bounds(day: date) -> tuple[str, str]:
    """Awal dan akhir (eksklusif) hari WIB `day` sebagai ISO UTC, format kolom `at` journal."""
    begin = datetime(day.year, day.month, day.day, tzinfo=UTC) - WIB
    return begin.isoformat(), (begin + timedelta(days=1)).isoformat()


def build_digest(conn: sqlite3.Connection, day: date, *, currency: str) -> str:
    start, end = day_bounds(day)
    lines = [f"📊 Daily summary {day.isoformat()} (WIB)", _equity_line(conn, start, end, currency)]
    closed, realized = _closed_trades(conn, start, end)
    lines.append(f"Closed trades: {closed} (realized {_signed(realized, currency)} {currency})")
    fills = _count(conn, "SELECT COUNT(*) FROM fills WHERE at >= ? AND at < ?", start, end)
    rejected = _count(
        conn,
        "SELECT COUNT(*) FROM risk_decisions WHERE decision = 'rejected'"
        " AND decided_at >= ? AND decided_at < ?",
        start,
        end,
    )
    lines.append(f"Fills: {fills} · Risk rejections: {rejected}")
    lines.append(f"LLM cost: {_llm_cost(conn, start, end)} USD")
    lines.append(f"Open positions: {_open_positions(conn)} · Kill switch: {_kill(conn)}")
    return "\n".join(lines)


def _equity_line(conn: sqlite3.Connection, start: str, end: str, currency: str) -> str:
    first = conn.execute(
        "SELECT equity FROM pnl_snapshots WHERE at >= ? AND at < ? ORDER BY at, rowid LIMIT 1",
        (start, end),
    ).fetchone()
    last = conn.execute(
        "SELECT equity FROM pnl_snapshots WHERE at < ? ORDER BY at DESC, rowid DESC LIMIT 1",
        (end,),
    ).fetchone()
    if not last:
        return "Equity: no snapshot yet"
    closing = from_db(last[0])
    if not first:
        return f"Equity: {_money(closing, currency)} {currency}"
    opening = from_db(first[0])
    change = _signed(closing - opening, currency)
    return (
        f"Equity: {_money(opening, currency)} → {_money(closing, currency)} {currency} ({change})"
    )


def _closed_trades(conn: sqlite3.Connection, start: str, end: str) -> tuple[int, Decimal]:
    rows = conn.execute(
        "SELECT realized_pnl FROM trades WHERE closed_at >= ? AND closed_at < ?", (start, end)
    ).fetchall()
    return len(rows), sum((from_db(r[0]) for r in rows), _ZERO)


def _llm_cost(conn: sqlite3.Connection, start: str, end: str) -> Decimal:
    rows = conn.execute(
        "SELECT cost_usd FROM llm_costs WHERE at >= ? AND at < ?", (start, end)
    ).fetchall()
    return sum((from_db(r[0]) for r in rows), _ZERO)


def _open_positions(conn: sqlite3.Connection) -> int:
    rows = conn.execute("SELECT qty FROM positions").fetchall()
    return sum(1 for (qty,) in rows if from_db(qty) != 0)


def _kill(conn: sqlite3.Connection) -> str:
    state = KillSwitchStore(conn).state()
    if state.global_mode is not None:
        return f"ON ({state.global_mode})"
    if state.venues:
        return "ON for " + ", ".join(f"{v} ({m})" for v, m in sorted(state.venues.items()))
    return "off"


def _count(conn: sqlite3.Connection, sql: str, start: str, end: str) -> int:
    return int(conn.execute(sql, (start, end)).fetchone()[0])


def _money(value: Decimal, currency: str) -> str:
    # IDR: bulat dengan pemisah ribuan; mata uang lain tetap seperti sebelumnya.
    return amount(value, currency) or str(value)


def _signed(value: Decimal, currency: str = "") -> str:
    text = signed_amount(value, currency)
    if text is not None:
        return text
    return f"+{value}" if value > 0 else str(value)
