"""Bacaan `state.db` dan folder strategi API v1 (U1): job penjadwal, papan pipeline, strategi.

`state.db` dibuka `mode=ro` sendiri (bukan koneksi trades). Papan memakai pembaca yang sama dengan
`taos board` dan bagian papan dashboard lama (`pipeline.queries`, B49); usulan sintesis selalu
berlabel "usulan, bukan order" dan dikirim sebagai teks.
"""

import sqlite3
from typing import cast

from taos.dashboard.api_journal import Json, Result, Row, text
from taos.dashboard.apictx import ProfileContext, open_db, unavailable
from taos.dashboard.apijson import dec, iso, safe_text
from taos.dashboard.board import NOT_CREATED, NOT_MIGRATED, PROPOSAL_MAX
from taos.dashboard.paging import decode_cursor, paginate
from taos.dashboard.skills_ro import load_strategies
from taos.pipeline.codec import loads
from taos.pipeline.model import PROPOSAL_LABEL
from taos.pipeline.queries import breakers, run_tasks

_JOBS = (
    "SELECT j.name, j.schedule, j.next_run_at, j.updated_at, r.status, r.slot, r.attempts,"
    " r.detail, r.started_at, r.finished_at FROM scheduler_jobs j"
    " LEFT JOIN scheduler_runs r ON r.id = (SELECT id FROM scheduler_runs r2 WHERE r2.job = j.name"
    "  ORDER BY r2.slot DESC LIMIT 1)"
    " WHERE j.name > ? ORDER BY j.name LIMIT ?"
)
_RUNS = (
    "SELECT rowid, created_at, id, name, trigger, status FROM pipeline_runs"
    " WHERE {cursor} ORDER BY created_at DESC, rowid DESC LIMIT ?"
)


def _job_json(row: Row) -> Json:
    name, schedule, next_run, updated, status, slot, attempts, detail, started, finished = row
    last = None
    if status is not None:
        last = {
            "status": str(status),
            "slot": iso(text(slot)) or text(slot),
            "attempts": int(str(attempts)),
            "detail": safe_text(detail),
            "started_at": iso(text(started)),
            "finished_at": iso(text(finished)),
        }
    return {
        "name": str(name),
        "schedule": str(schedule),
        "next_run_at": iso(text(next_run)),
        "updated_at": iso(text(updated)),
        "last_run": last,
    }


def jobs(ctx: ProfileContext) -> Result:
    limit = ctx.query.limit()
    cursor = ctx.query.get("cursor")
    after = str(decode_cursor("jobs", cursor, shape="s")[0]) if cursor is not None else ""
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = _read(conn, _JOBS, (after, limit + 1))
    page = paginate("jobs", rows, limit=limit, key=lambda r: (str(r[0]),))
    return [_job_json(r) for r in page.items], page.meta()


def _read(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> list[Row]:
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        raise unavailable(f"state.db is busy or unreadable: {type(exc).__name__}") from None


# --- papan pipeline -------------------------------------------------------------------------


def _task_json(conn: sqlite3.Connection, run_id: str) -> list[Json]:
    return [
        {
            "id": t.id,
            "key": t.key,
            "kind": t.kind,
            "status": t.status,
            "attempts": t.attempts,
            "max_attempts": t.max_attempts,
            "error": safe_text(t.error or None) if t.status != "done" else None,
        }
        for t in run_tasks(conn, run_id)
    ]


def _counts(conn: sqlite3.Connection, run_id: str) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) FROM pipeline_tasks WHERE run_id = ? GROUP BY status", (run_id,)
    ).fetchall()
    return {str(s): int(n) for s, n in rows}


def _run_json(conn: sqlite3.Connection, row: Row) -> Json:
    _rowid, created, run_id, name, trigger, status = row
    return {
        "id": str(run_id),
        "name": str(name),
        "trigger": str(trigger),
        "status": str(status),
        "created_at": iso(str(created)),
        "counts": _counts(conn, str(run_id)),
        "tasks": _task_json(conn, str(run_id)),
    }


def _proposal(conn: sqlite3.Connection) -> Json | None:
    row = conn.execute(
        "SELECT run_id, result, finished_at FROM pipeline_tasks"
        " WHERE kind = 'synthesis' AND status = 'done' AND result IS NOT NULL"
        " ORDER BY finished_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    proposal = str(loads(str(row[1])).get("proposal", "")).strip()[:PROPOSAL_MAX]
    if not proposal:
        return None
    return {
        "text": safe_text(proposal),
        "run_id": str(row[0]),
        "at": iso(text(row[2])),
        "label": PROPOSAL_LABEL,
    }


def _board(ctx: ProfileContext, conn: sqlite3.Connection) -> Result:
    limit = ctx.query.limit(default=10, maximum=20)  # tiap run membawa tugasnya: halaman kecil
    cursor = ctx.query.get("cursor")
    clause, params = "1 = 1", ()
    if cursor is not None:
        clause, params = (
            "(created_at, rowid) < (?, ?)",
            tuple(decode_cursor("pipeline", cursor, shape="si")),
        )
    rows = conn.execute(_RUNS.format(cursor=clause), (*params, limit + 1)).fetchall()
    page = paginate(
        "pipeline", rows, limit=limit, key=lambda r: (str(r[1]), int(cast("int", r[0])))
    )
    data = {
        "available": True,
        "note": None if page.items else "no runs yet",
        "runs": [_run_json(conn, r) for r in page.items],
        "breakers": [
            {"kind": b.kind, "state": b.state, "until": iso(b.opened_until)}
            for b in breakers(conn)
            if b.state != "closed"
        ],
        "proposal": _proposal(conn),
    }
    return data, page.meta()


def _not_available(note: str) -> Result:
    data: Json = {"available": False, "note": note, "runs": [], "breakers": [], "proposal": None}
    return data, {"limit": 0, "next_cursor": None}


def pipeline(ctx: ProfileContext) -> Result:
    if not ctx.paths.state_db.is_file():
        return _not_available(NOT_CREATED)
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        try:
            return _board(ctx, conn)
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return _not_available(NOT_MIGRATED)
            raise unavailable(f"state.db is busy or unreadable: {type(exc).__name__}") from None


# --- strategi -------------------------------------------------------------------------------

_LAST_SIGNAL = (
    "SELECT s.created_at, s.symbol, s.direction, (SELECT r.decision FROM order_intents i"
    "  JOIN risk_decisions r ON r.intent_id = i.id WHERE i.signal_id = s.id"
    "  ORDER BY r.rowid DESC LIMIT 1)"
    " FROM signals s WHERE s.strategy_id IN (SELECT id FROM strategies WHERE name = ?)"
    " ORDER BY s.created_at DESC LIMIT 1"
)


def last_signal(ctx: ProfileContext, name: str) -> Json | None:
    row = ctx.conn.execute(_LAST_SIGNAL, (name,)).fetchone()
    if row is None:
        return None
    return {
        "at": iso(str(row[0])),
        "symbol": str(row[1]),
        "direction": str(row[2]),
        "decision": text(row[3]),
    }


def strategies(ctx: ProfileContext) -> Result:
    report = load_strategies(ctx.paths.skills)
    specs = sorted((s.spec for s in report.strategies), key=lambda s: s.name)
    cursor = ctx.query.get("cursor")
    if cursor is not None:
        after = str(decode_cursor("strategies", cursor, shape="s")[0])
        specs = [s for s in specs if s.name > after]
    page = paginate("strategies", specs, limit=ctx.query.limit(), key=lambda s: (s.name,))
    items = [
        {
            "name": s.name,
            "version": s.version,
            "status": s.status,
            "decision_mode": s.decision_mode,
            "timeframe": s.timeframe,
            "schedule": s.schedule,
            "symbols": list(s.symbols),
            "venues": list(s.venues),
            "sides": s.sides,
            "leverage": dec(s.leverage),
            "last_signal": last_signal(ctx, s.name),
        }
        for s in page.items
    ]
    return items, {**page.meta(), "load_errors": len(report.errors)}
