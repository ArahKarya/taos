"""Agent (U2, B59): metadata sesi agent dan memori, dari state.db `mode=ro`.

Hanya metadata sesi (asal, induk delegasi, model, status, token, biaya, jumlah pesan/tool call):
isi pesan, prompt sistem, dan argumen tool TIDAK pernah dikirim. Entri memori disensor dan
dibatasi panjang serta jumlahnya.
"""

import json
from typing import cast

from taos.dashboard.api_journal import Json, Result, Row, num, text
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import iso, safe_clip, safe_text
from taos.dashboard.paging import decode_cursor, paginate

ORIGINS = ("operator", "scheduler", "gateway", "webhook", "subagent")
MAX_ENTRY = 500
MAX_ENTRIES = 100

SESSIONS_SQL = (
    "SELECT s.rowid, s.started_at, s.id, s.origin, s.parent_id, s.model, s.status,"
    " s.strategy_id, s.ended_at, s.input_tokens, s.output_tokens, s.cost_usd,"
    " (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id),"
    " (SELECT json_group_object(status, n) FROM (SELECT c.status, COUNT(*) AS n"
    "   FROM tool_calls c WHERE c.session_id = s.id GROUP BY c.status))"
    " FROM sessions s WHERE {origin} {cursor} ORDER BY s.started_at DESC, s.rowid DESC LIMIT ?"
)
_SESSION_CURSOR = " AND (s.started_at, s.rowid) < (?, ?)"


def _session_json(row: Row) -> Json:
    _rowid, started, sid, origin, parent, model, status, strategy, ended = row[:9]
    tokens_in, tokens_out, cost, messages, calls = row[9:]
    counts = cast("dict[str, object]", json.loads(str(calls))) if calls else {}
    return {
        "id": str(sid),
        "origin": str(origin),
        "parent_id": text(parent),
        "model": str(model),
        "status": str(status),
        "strategy": safe_text(strategy),
        "started_at": iso(str(started)),
        "ended_at": iso(text(ended)),
        "input_tokens": int(str(tokens_in)),
        "output_tokens": int(str(tokens_out)),
        "cost_usd": num(cost),
        "messages": int(str(messages)),
        "tool_calls": {str(k): int(str(v)) for k, v in counts.items()},
    }


def sessions(ctx: ProfileContext) -> Result:
    origin = ctx.query.get("origin")
    if origin is not None:
        origin = ctx.query.choice("origin", ORIGINS, "")
    scope = f"sessions:{origin or ''}"
    limit = ctx.query.limit()
    params: list[object] = [origin] if origin else []
    cursor = ctx.query.get("cursor")
    where = ""
    if cursor is not None:
        where = _SESSION_CURSOR
        params.extend(decode_cursor(scope, cursor, shape="si"))
    sql = SESSIONS_SQL.format(origin="s.origin = ?" if origin else "1 = 1", cursor=where)
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = conn.execute(sql, (*params, limit + 1)).fetchall()
    page = paginate(scope, rows, limit=limit, key=lambda r: (str(r[1]), int(cast("int", r[0]))))
    return [_session_json(r) for r in page.items], page.meta()


def _notes(row: Row | None) -> Json:
    if row is None:
        return {"entries": [], "updated_at": None, "truncated": False}
    try:
        raw: object = json.loads(str(row[0]))
    except ValueError:
        raw = []
    values = [str(e) for e in cast("list[object]", raw)] if isinstance(raw, list) else []
    entries: list[str] = []
    cut = len(values) > MAX_ENTRIES
    for value in values[:MAX_ENTRIES]:
        entry, clipped = safe_clip(value, raw_limit=MAX_ENTRY * 2, limit=MAX_ENTRY)
        entries.append(entry)
        cut = cut or clipped
    return {"entries": entries, "updated_at": iso(text(row[1])), "truncated": cut}


def memory(ctx: ProfileContext) -> Result:
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        notes = {
            kind: conn.execute(
                "SELECT entries, updated_at FROM memory_notes WHERE kind = ?", (kind,)
            ).fetchone()
            for kind in ("agent_notes", "operator_profile")
        }
        pending = conn.execute(
            "SELECT COUNT(*) FROM memory_proposals WHERE status = 'pending'"
        ).fetchone()
        review = conn.execute(
            "SELECT at, trades, status, detail FROM memory_reviews ORDER BY id DESC LIMIT 1"
        ).fetchone()
    last = None
    if review is not None:
        last = {"at": iso(str(review[0])), "trades": int(str(review[1])),
                "status": str(review[2]), "detail": safe_text(review[3])}  # fmt: skip
    data: Json = {
        "agent_notes": _notes(notes["agent_notes"]),
        "operator_profile": _notes(notes["operator_profile"]),
        "proposals": {"pending": int(str(pending[0]))},
        "last_review": last,
    }
    return data, {}
