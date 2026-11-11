"""Bacaan trades.db untuk dashboard. Semua fungsi hanya SELECT; koneksi dibuka `mode=ro`.

Sedapat mungkin memakai pembaca yang sudah ada (OmsJournal, KillSwitchStore, notices, ledger biaya)
agar angka dashboard sama dengan `taos status`, digest, dan R17.
"""

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from taos.dashboard import fmt
from taos.dashboard.views import (
    KillView,
    OrderView,
    PositionView,
    ReconciliationView,
    SignalView,
)
from taos.gateway.notices import SOURCES, dicts, max_rowid, read_new
from taos.journal.decimal_codec import from_db
from taos.oms.costs import LlmCostLedger
from taos.oms.journal import OmsJournal
from taos.risk.killswitch import KillSwitchStore


@dataclass(frozen=True)
class EquityView:
    latest: Decimal | None
    equity: str
    pnl_today: str
    drawdown_pct: str


def kill_state(conn: sqlite3.Connection) -> KillView:
    state = KillSwitchStore(conn).state()
    return KillView(state.global_mode, dict(sorted(state.venues.items())))


def equity(conn: sqlite3.Connection, now: datetime, currency: str = "") -> EquityView:
    row = conn.execute(
        "SELECT equity FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return EquityView(None, "-", "-", "-")
    latest = from_db(row[0])
    day_start, peak = OmsJournal(conn).day_start_and_peak(now)
    pnl = fmt.signed(latest - day_start, currency) if day_start is not None else "-"
    drawdown = "-"
    if peak is not None and peak > 0:
        drawdown = fmt.pct(max(peak - latest, Decimal(0)) / peak * 100)
    return EquityView(latest, fmt.money(latest, currency), pnl, drawdown)


def positions(conn: sqlite3.Connection, currency: str = "") -> tuple[PositionView, ...]:
    return tuple(
        PositionView(
            venue=p.venue,
            symbol=p.symbol,
            side="long" if p.qty > 0 else "short",
            qty=fmt.num(abs(p.qty)),
            avg_entry=fmt.price(p.avg_entry, p.symbol),
            stop=fmt.price(p.stop_price, p.symbol),
            stop_mode=p.stop_mode or "-",
            leverage=fmt.num(p.leverage),
            liquidation_price=fmt.num(p.liquidation_price),
            # Margin isolated awal = notional / leverage (journal tidak menyimpan margin live).
            margin=(
                fmt.money(abs(p.qty) * p.avg_entry / p.leverage, currency) if p.leverage else "-"
            ),
            realized_pnl=fmt.money(p.realized_pnl, currency),
        )
        for p in OmsJournal(conn).positions()
    )


def active_orders(conn: sqlite3.Connection) -> tuple[OrderView, ...]:
    return tuple(
        OrderView(
            venue=o.venue,
            symbol=o.symbol,
            role=o.role,
            side=o.side,
            type=o.type,
            status=o.status,
            qty=fmt.num(o.qty),
            filled_qty=fmt.num(o.filled_qty),
            price=fmt.price(
                o.limit_price if o.limit_price is not None else o.trigger_price, o.symbol
            ),
            created_at=fmt.wib(o.created_at.isoformat()),
        )
        for o in OmsJournal(conn).active_orders()
    )


_SIGNALS_SQL = (
    "SELECT s.created_at, COALESCE(st.name, s.strategy_id), s.venue, s.symbol, s.direction,"
    " s.rationale, r.decision, r.failed_check, r.details_json"
    " FROM signals s LEFT JOIN strategies st ON st.id = s.strategy_id"
    " LEFT JOIN order_intents i ON i.signal_id = s.id"
    " LEFT JOIN risk_decisions r ON r.intent_id = i.id"
    " ORDER BY s.created_at DESC, s.rowid DESC LIMIT ?"
)


def signals(conn: sqlite3.Connection, limit: int) -> tuple[SignalView, ...]:
    rows = conn.execute(_SIGNALS_SQL, (limit,)).fetchall()
    return tuple(_signal(row) for row in rows)


def _signal(row: tuple[object, ...]) -> SignalView:
    at, strategy, venue, symbol, direction, rationale, decision, failed, details = row
    reason = ""
    if failed is not None:
        reason = next(
            (str(d.get("detail") or "") for d in dicts(str(details)) if d.get("check") == failed),
            "",
        )
    return SignalView(
        at=fmt.wib(str(at)),
        strategy=str(strategy),
        venue=str(venue),
        symbol=str(symbol),
        direction=str(direction),
        rationale=str(rationale),
        decision=str(decision) if decision is not None else "no intent",
        failed_check=str(failed) if failed is not None else "",
        reason=reason,
    )


def reconciliations(conn: sqlite3.Connection) -> tuple[ReconciliationView, ...]:
    latest = OmsJournal(conn).latest_reconciliations()
    return tuple(
        ReconciliationView(venue, str(r["status"]), fmt.wib(str(r["at"])), _count(r["diffs"]))
        for venue, r in latest.items()
    )


def _count(diffs: object) -> int:
    return len(diffs) if isinstance(diffs, list) else 0  # pyright: ignore[reportUnknownArgumentType]


def llm_cost_today(conn: sqlite3.Connection, now: datetime) -> Decimal:
    # Ledger yang sama dengan R17: hari trading WIB, hanya biaya yang dihargai.
    spent, _unpriced = LlmCostLedger(conn, lock=threading.RLock(), clock=lambda: now).today()
    return spent


def notices(conn: sqlite3.Connection, per_source: int) -> tuple[str, ...]:
    """Notice terakhir per sumber (teks yang sama dengan notifikasi Telegram)."""
    texts: list[str] = []
    for source in SOURCES:
        cursor = max(max_rowid(conn, source.table) - per_source, 0)
        found, _last = read_new(conn, source, cursor)
        texts.extend(n.text for n in found[-per_source:])
    return tuple(texts)
