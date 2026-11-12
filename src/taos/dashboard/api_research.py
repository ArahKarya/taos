"""Riset & Pipeline (U2, B59): klasifikasi event, status kanal riset, detail run papan pipeline.

Semua dari state.db (`mode=ro`), config profil, dan `research_state.json` (hanya jeda/cooldown;
`HealthState` hanya MEMBACA berkas saat dibuat). Dashboard tidak membaca `.env`, jadi apakah kunci
kanal sudah diisi tidak diketahui di sini (`secrets_checked: false`; cek lewat `taos doctor`).
"""

import json
import sqlite3
from datetime import UTC, datetime
from typing import cast

from taos.dashboard.api_journal import Json, Result, Row, num, text
from taos.dashboard.apictx import ProfileContext, open_db, unavailable
from taos.dashboard.apijson import ApiError, iso, safe_clip, safe_text
from taos.dashboard.paging import decode_cursor, paginate
from taos.dashboard.skills_ro import load_strategies
from taos.pipeline.codec import loads
from taos.pipeline.model import PROPOSAL_LABEL
from taos.research.service import STATE_FILE, build_channels
from taos.research.state import HealthState, Pause
from taos.skills.schema import EventSignal

MAX_TASKS = 100
PROPOSAL_MAX = 4000
NOT_FOUND = ApiError(404, "not_found", "not found")

# --- event ---------------------------------------------------------------------------------

EVENTS_SQL = (
    "SELECT e.rowid, e.classified_at, e.id, e.strategy, e.symbol, e.bias, e.confidence,"
    " e.expires_at, e.model, e.cost_usd, e.sources FROM signal_events e"
    " WHERE {filters} {cursor} ORDER BY e.classified_at DESC, e.rowid DESC LIMIT ?"
)
EVENT_CURSOR = " AND (e.classified_at, e.rowid) < (?, ?)"


def _sources(raw: object) -> list[Json]:
    try:
        value: object = json.loads(str(raw))
    except ValueError:
        return []
    items = cast("list[object]", value) if isinstance(value, list) else []
    return [
        {k: safe_text(cast("Json", s).get(k)) for k in ("id", "channel", "url", "title")}
        for s in items
        if isinstance(s, dict)
    ]


def _event_json(row: Row, now: datetime) -> Json:
    _rowid, classified, eid, strategy, symbol, bias, confidence, expires = row[:8]
    model, cost, sources = row[8:]
    expires_at = datetime.fromisoformat(str(expires))
    return {
        "id": str(eid),
        "strategy": str(strategy),
        "symbol": str(symbol),
        "bias": str(bias),
        "confidence": num(confidence),
        "classified_at": iso(str(classified)),
        "expires_at": iso(expires_at),
        "active": expires_at > now,
        "model": str(model),
        "cost_usd": num(cost),
        "sources": _sources(sources),
    }


def events(ctx: ProfileContext) -> Result:
    strategy, symbol = ctx.query.text("strategy"), ctx.query.text("symbol", max_len=40)
    clauses = [c for c, v in (("e.strategy = ?", strategy), ("e.symbol = ?", symbol)) if v]
    params: list[object] = [v for v in (strategy, symbol) if v]
    scope = f"events:{strategy or ''}:{symbol or ''}"
    limit = ctx.query.limit()
    cursor = ctx.query.get("cursor")
    where = ""
    if cursor is not None:
        where = EVENT_CURSOR
        params.extend(decode_cursor(scope, cursor, shape="si"))
    sql = EVENTS_SQL.format(filters=" AND ".join(clauses) or "1 = 1", cursor=where)
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = _rows(conn, sql, (*params, limit + 1))
    page = paginate(scope, rows, limit=limit, key=lambda r: (str(r[1]), int(cast("int", r[0]))))
    return [_event_json(r, ctx.now) for r in page.items], page.meta()


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> list[Row]:
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        raise unavailable(f"state.db is busy or unreadable: {type(exc).__name__}") from None


# --- kanal riset ---------------------------------------------------------------------------


def _pause(pause: Pause) -> tuple[str, str | None]:
    return pause.code, iso(datetime.fromtimestamp(pause.until, tz=UTC))


def _channels(ctx: ProfileContext) -> list[Json]:
    snapshot = HealthState(ctx.paths.root / STATE_FILE).snapshot()
    items: list[Json] = []
    for channel in build_channels(ctx.config):
        cooldown = snapshot["cooldowns"].get(channel.name)
        pauses: list[Json] = []
        for key, pause in sorted(snapshot["pauses"].items()):
            name, _, rest = key.partition("/")
            action, _, backend = rest.partition("/")
            if name == channel.name:
                code, until = _pause(pause)
                pauses.append({"action": action, "backend": backend, "code": code, "until": until})
        status = "cooldown" if cooldown else "paused" if pauses else "no_recorded_problem"
        items.append({
            "name": channel.name,
            "tier": channel.tier,
            "actions": [a.name for a in channel.actions],
            "domains": list(channel.domains),
            "requires_secrets": sorted(channel.requires_secrets),
            "optional_secrets": sorted(channel.optional_secrets),
            "secrets_checked": False,
            "status": status,
            "cooldown": dict(zip(("code", "until"), _pause(cooldown), strict=True))
            if cooldown else None,
            "pauses": pauses,
        })  # fmt: skip
    return items


_LAST_ATTEMPT = (
    "SELECT attempted_at, outcome FROM signal_event_attempts WHERE strategy = ? AND symbol = ?"
    " ORDER BY attempted_at DESC LIMIT 1"
)
_LAST_EVENT = (
    "SELECT classified_at, bias FROM signal_events WHERE strategy = ? AND symbol = ?"
    " ORDER BY classified_at DESC LIMIT 1"
)


def _event_feeds(ctx: ProfileContext) -> list[Json]:
    pairs = sorted(
        (s.spec.name, symbol)
        for s in load_strategies(ctx.paths.skills).strategies
        if any(isinstance(sig, EventSignal) for sig in s.spec.signals)
        for symbol in s.spec.symbols
    )
    if not pairs or not ctx.paths.state_db.is_file():
        return []
    feeds: list[Json] = []
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        for strategy, symbol in pairs:
            attempt = conn.execute(_LAST_ATTEMPT, (strategy, symbol)).fetchone()
            event = conn.execute(_LAST_EVENT, (strategy, symbol)).fetchone()
            feeds.append({
                "strategy": strategy,
                "symbol": symbol,
                "last_attempt_at": iso(text(attempt[0])) if attempt else None,
                "last_outcome": text(attempt[1]) if attempt else None,
                "last_event_at": iso(text(event[0])) if event else None,
                "last_bias": text(event[1]) if event else None,
            })  # fmt: skip
    return feeds


def research(ctx: ProfileContext) -> Result:
    config = ctx.config.research
    data: Json = {
        "channels": _channels(ctx),
        "budget": {
            "max_calls": config.max_calls,
            "window_minutes": config.window_minutes,
            "web_search": config.web_search,
        },
        "state_available": (ctx.paths.root / STATE_FILE).is_file(),
        "event_feeds": _event_feeds(ctx),
    }
    return data, {}


# --- detail run pipeline -------------------------------------------------------------------

_RUN = "SELECT id, name, trigger, status, created_at, finished_at FROM pipeline_runs WHERE id = ?"
TASKS_SQL = (
    "SELECT t.id, t.key, t.kind, t.status, t.attempts, t.max_attempts, t.tolerate_failed,"
    " t.created_at, t.updated_at, t.finished_at, t.error, t.result,"
    " (SELECT json_group_array(deps.key) FROM (SELECT d.key FROM pipeline_edges e"
    "   JOIN pipeline_tasks d ON d.id = e.depends_on WHERE e.task_id = t.id ORDER BY d.rowid) deps)"
    " FROM pipeline_tasks t WHERE t.run_id = ? ORDER BY t.rowid LIMIT ?"
)


def trigger_kind(trigger: str) -> str:
    prefix = trigger.partition(":")[0]
    known = {"schedule", "cli", "cli-inline", "webhook", "web"}  # `web`: aksi web U3 (B60)
    return prefix if prefix in known else "other"


def elapsed(start: object, end: object) -> int | None:
    if start is None or end is None:
        return None
    delta = datetime.fromisoformat(str(end)) - datetime.fromisoformat(str(start))
    return max(int(delta.total_seconds()), 0)


def _proposal(kind: object, status: object, result: object) -> Json | None:
    if kind != "synthesis" or status != "done" or not result:
        return None
    raw = str(loads(str(result)).get("proposal", "")).strip()
    if not raw:
        return None
    textual, _cut = safe_clip(raw, raw_limit=PROPOSAL_MAX * 2, limit=PROPOSAL_MAX)
    return {"text": textual, "label": PROPOSAL_LABEL}


def _task_json(row: Row) -> Json:
    tid, key, kind, status, attempts, max_attempts, tolerate, created, updated = row[:9]
    finished, error, result, after = row[9:]
    return {
        "id": str(tid),
        "key": str(key),
        "kind": str(kind),
        "status": str(status),
        "attempts": int(str(attempts)),
        "max_attempts": int(str(max_attempts)),
        "depends_on": [str(k) for k in cast("list[object]", json.loads(str(after or "[]")))],
        "tolerate_failed": bool(tolerate),
        "created_at": iso(str(created)),
        "updated_at": iso(str(updated)),
        "finished_at": iso(text(finished)),
        "elapsed_s": elapsed(created, finished),
        "error": safe_text(error or None) if status != "done" else None,
        "proposal": _proposal(kind, status, result),
    }


def pipeline_run(ctx: ProfileContext, run_id: str) -> Result:
    if len(run_id) > 64 or not run_id.isprintable():
        raise NOT_FOUND
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        run = conn.execute(_RUN, (run_id,)).fetchone()
        if run is None:
            raise NOT_FOUND
        tasks = _rows(conn, TASKS_SQL, (run_id, MAX_TASKS))
    counts: dict[str, int] = {}
    for task in tasks:
        counts[str(task[3])] = counts.get(str(task[3]), 0) + 1
    rid, name, trigger, status, created, finished = run
    data: Json = {
        "id": str(rid),
        "name": safe_text(name),
        "trigger": safe_text(trigger),
        "trigger_kind": trigger_kind(str(trigger)),
        "status": str(status),
        "created_at": iso(str(created)),
        "finished_at": iso(text(finished)),
        "elapsed_s": elapsed(created, finished),
        "counts": counts,
        "cost": {"per_task": False, "note_code": "cost_not_per_task", "llm_task": "pipeline"},
        "tasks": [_task_json(t) for t in tasks],
    }
    return data, {}
