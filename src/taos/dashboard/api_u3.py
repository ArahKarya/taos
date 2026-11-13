"""Bacaan U3 (B60): kemampuan aksi, job backtest, usulan memori, giliran chat web.

Semua dari state.db `mode=ro` (ditulis daemon) atau `ui.hello` daemon. Teks bebas disensor
(`safe_text`). Giliran chat hanya milik login peminta: operator tidak membaca chat orang lain.
"""

import json
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from taos.config.profile import ProfileError, profile_paths
from taos.dashboard.api_journal import Json, Result, Row, text
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import ApiError, age_s, iso, safe_text
from taos.dashboard.daemon import NO_UI_SOCKET, no_daemon_reason
from taos.dashboard.identity import Actor
from taos.dashboard.paging import decode_cursor, paginate
from taos.memory.store import proposal_check
from taos.webactions.schema import RATE_LIMITS, SPECS

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

NOT_FOUND = ApiError(404, "not_found", "not found")
_JOB_ID = re.compile(r"bt-[0-9a-f]{8,32}")
_TURN_ID = re.compile(r"t-[0-9a-f]{8,32}")
_STRATEGY = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MAX_WAIT_S = 25
POLL_S = 0.5
MAX_ENTRY = 500


# --- kemampuan --------------------------------------------------------------------------------


def capabilities(app: "DashboardApp", name: str, actor: Actor) -> Result:
    try:
        hello = app.actions.hello(profile_paths(name))
    except ProfileError:
        raise NOT_FOUND from None
    has_actions = hello is not None and "ui.action" in cast("list[str]", hello.get("methods", []))
    reason = actor.reason
    if reason is None and hello is None:
        reason = _daemon_reason(name)
    elif reason is None and not has_actions:
        reason = "daemon_actions_off"
    chat = cast("dict[str, Any]", hello.get("chat")) if hello and hello.get("chat") else None
    data: Json = {
        "available": reason is None,
        "reason": reason,
        "identity": actor.json(),
        "daemon": {"ui_socket": hello is not None,
                   "version": str(hello["version"]) if hello and "version" in hello else None},
        "actions": [_action(spec_name) for spec_name in SPECS],
        "chat": {"available": bool(chat and chat.get("available")),
                 "reason": None if chat and chat.get("available") else "chat_unavailable"},
    }  # fmt: skip
    return data, {}


def _daemon_reason(name: str) -> str:
    found = no_daemon_reason(profile_paths(name))
    return "daemon_no_ui_socket" if found == NO_UI_SOCKET else "daemon_down"


def _action(name: str) -> Json:
    spec = SPECS[name]
    limit, window = RATE_LIMITS[spec.klass]
    return {"name": name, "confirm": spec.confirm, "reason_required": spec.reason,
            "rate_limit": {"limit": limit, "window_s": window}}  # fmt: skip


# --- backtest ---------------------------------------------------------------------------------

_JOB_COLUMNS = (
    "rowid, created_at, id, strategy, mode, params, status, requested_by, node, started_at,"
    " finished_at, summary, error"
)


def _loads(raw: object) -> dict[str, object] | None:
    if raw is None:
        return None
    try:
        value = json.loads(str(raw))
    except ValueError:
        return None
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def _elapsed(started: object, finished: object) -> int | None:
    if started is None or finished is None:
        return None
    return age_s(str(started), datetime.fromisoformat(str(finished)))


def _job_json(row: Row) -> Json:
    _rowid, created, jid, strategy, mode, params, status, by, node, started, finished = row[:11]
    summary, error = row[11], row[12]
    found = _loads(summary)
    return {
        "id": str(jid), "strategy": str(strategy), "mode": str(mode),
        "status": str(status), "params": _loads(params) or {}, "requested_by": text(by),
        "node": text(node), "created_at": iso(str(created)), "started_at": iso(text(started)),
        "finished_at": iso(text(finished)), "elapsed_s": _elapsed(started, finished),
        "summary": {k: _summary_text(v) for k, v in found.items()} if found else None,
        "error": safe_text(error),
    }  # fmt: skip


def _summary_text(value: object) -> str:
    """Ringkasan = teks; boolean JSON (`trial_recorded`, review L2) ditulis seperti di JSON."""
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


def backtests(ctx: ProfileContext) -> Result:
    strategy = ctx.query.get("strategy")
    if strategy is not None and not _STRATEGY.fullmatch(strategy):
        raise ApiError(400, "bad_request", "strategy is not valid")
    scope = f"backtests:{strategy or ''}"
    limit = ctx.query.limit()
    clauses, params = ["1 = 1"], list[object]()
    if strategy:
        clauses.append("strategy = ?")
        params.append(strategy)
    cursor = ctx.query.get("cursor")
    if cursor is not None:
        clauses.append("(created_at, rowid) < (?, ?)")
        params.extend(decode_cursor(scope, cursor, shape="si"))
    sql = (f"SELECT {_JOB_COLUMNS} FROM backtest_jobs WHERE {' AND '.join(clauses)}"  # noqa: S608
           " ORDER BY created_at DESC, rowid DESC LIMIT ?")  # fmt: skip
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = conn.execute(sql, (*params, limit + 1)).fetchall()
    page = paginate(scope, rows, limit=limit, key=lambda r: (str(r[1]), int(cast("int", r[0]))))
    return [_job_json(r) for r in page.items], page.meta()


def backtest(ctx: ProfileContext, job_id: str) -> Result:
    if not _JOB_ID.fullmatch(job_id):
        raise NOT_FOUND
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        row = conn.execute(
            f"SELECT {_JOB_COLUMNS}, result FROM backtest_jobs WHERE id = ?",  # noqa: S608
            (job_id,),
        ).fetchone()
    if row is None:
        raise NOT_FOUND
    return {**_job_json(row[:13]), "result": _loads(row[13])}, {}


def recent_backtests(ctx: ProfileContext, strategy: str) -> list[Json]:
    """Untuk detail strategi (U2): 5 job terakhir; tabel belum ada = daftar kosong."""
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = conn.execute(
            f"SELECT {_JOB_COLUMNS} FROM backtest_jobs WHERE strategy = ?"  # noqa: S608
            " ORDER BY created_at DESC, rowid DESC LIMIT 5",
            (strategy,),
        ).fetchall()
    return [_job_json(r) for r in rows]


# --- memori -----------------------------------------------------------------------------------


def proposals(ctx: ProfileContext) -> Result:
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = conn.execute(
            "SELECT id, entry, created_at FROM memory_proposals WHERE status = 'pending'"
            " ORDER BY id LIMIT 200"
        ).fetchall()
    items = [
        {"id": int(str(r[0])), "entry": safe_text(str(r[1])[:MAX_ENTRY]),
         "check": proposal_check(str(r[1])), "created_at": iso(str(r[2]))}
        for r in rows
    ]  # fmt: skip
    return items, {"limit": len(items), "next_cursor": None}


# --- chat -------------------------------------------------------------------------------------

_TURN_COLUMNS = "rowid, created_at, id, status, login, node, prompt, reply, session_id, finished_at"


def _turn_json(row: Row) -> Json:
    _rowid, created, tid, status, login, node, prompt, reply, session, finished = row
    return {
        "id": str(tid), "status": str(status), "login": str(login), "node": text(node),
        "prompt": safe_text(prompt), "reply": safe_text(reply), "session_id": text(session),
        "created_at": iso(str(created)), "finished_at": iso(text(finished)),
    }  # fmt: skip


def _login(actor: Actor) -> str:
    if actor.login is None:
        raise ApiError(403, actor.reason or "identity_unavailable", "no Tailscale identity")
    return actor.login


def chat_turns(ctx: ProfileContext, actor: Actor) -> Result:
    login = _login(actor)
    scope = "chat_turns"
    limit = ctx.query.limit()
    params: list[object] = [login]
    where = ""
    cursor = ctx.query.get("cursor")
    if cursor is not None:
        where = " AND (created_at, rowid) < (?, ?)"
        params.extend(decode_cursor(scope, cursor, shape="si"))
    sql = (f"SELECT {_TURN_COLUMNS} FROM web_chat_turns WHERE login = ?{where}"  # noqa: S608
           " ORDER BY created_at DESC, rowid DESC LIMIT ?")  # fmt: skip
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = conn.execute(sql, (*params, limit + 1)).fetchall()
    page = paginate(scope, rows, limit=limit, key=lambda r: (str(r[1]), int(cast("int", r[0]))))
    return [_turn_json(r) for r in page.items], page.meta()


def chat_turn(
    ctx: ProfileContext, actor: Actor, turn_id: str, *, sleep: Callable[[float], None] = time.sleep
) -> Result:
    """Long-poll: jawab begitu giliran selesai, atau setelah `wait` detik (0..25)."""
    login = _login(actor)
    if not _TURN_ID.fullmatch(turn_id):
        raise NOT_FOUND
    wait = _wait(ctx.query.get("wait"))
    deadline = time.monotonic() + wait
    while True:
        with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
            row = conn.execute(
                f"SELECT {_TURN_COLUMNS} FROM web_chat_turns WHERE id = ? AND login = ?",  # noqa: S608
                (turn_id, login),
            ).fetchone()
        if row is None:
            raise NOT_FOUND  # giliran login lain = tidak ada (tidak bocor)
        if row[3] != "pending" or time.monotonic() >= deadline:
            return _turn_json(row), {}
        sleep(POLL_S)


def _wait(raw: str | None) -> float:
    if raw is None:
        return 0.0
    if not raw.isascii() or not raw.isdigit() or not 0 <= int(raw) <= MAX_WAIT_S:
        raise ApiError(400, "bad_request", f"wait must be an integer 0..{MAX_WAIT_S}")
    return float(raw)
