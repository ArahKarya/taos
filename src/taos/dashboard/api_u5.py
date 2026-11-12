"""Bacaan U5 (B63): checklist promosi (dievaluasi DAEMON lewat `ui.promotion`) dan riwayatnya.

Dashboard tidak mengevaluasi sendiri: hanya daemon yang bisa memeriksa rahasia di `.env`, dan
aturan harus satu tempat (`taos.promote.assess` + gerbang web). Daemon tidak bisa ditanya =
`evaluated: false` dengan alasannya, bukan checklist karangan. Riwayat dari `promotion_events`
(state.db `mode=ro`). Semua teks disensor ulang (`safe_text`).
"""

import json
import re
import threading
import time
from typing import TYPE_CHECKING, Any, cast

from taos.dashboard.api_journal import Json, Result, Row, text
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import ApiError, iso, safe_text
from taos.dashboard.daemon import NO_UI_SOCKET, DaemonActionError, no_daemon_reason
from taos.dashboard.paging import decode_cursor, paginate
from taos.promotion.view import unavailable_json

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

_PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
CACHE_TTL_S = 10.0
_KEEP_RAW = frozenset({"id", "status", "source", "mode", "state", "event"})
_cache: dict[tuple[str, ...], tuple[float, Json]] = {}
_cache_lock = threading.Lock()


def _params(ctx: ProfileContext) -> dict[str, object]:
    params: dict[str, object] = {}
    for query, key in (("paper", "paper_profile"), ("script", "script_profile")):
        value = ctx.query.get(query)
        if value is not None and not _PROFILE.fullmatch(value):
            raise ApiError(400, "bad_request", f"{query} is not a valid profile name")
        params[key] = value
    params["baselines"] = ctx.query.choice("baselines", ("true", "false"), "false") == "true"
    return params


def promotion(ctx: ProfileContext, app: "DashboardApp") -> Result:
    params = _params(ctx)
    key = (str(ctx.paths.root), *(str(v) for v in params.values()))
    with _cache_lock:
        found = _cache.get(key)
    if found is not None and time.monotonic() - found[0] < CACHE_TTL_S:
        return found[1], {}
    data = _ask(ctx, app, params)
    if data.get("evaluated"):
        with _cache_lock:
            if len(_cache) > 64:
                _cache.clear()
            _cache[key] = (time.monotonic(), data)
    return data, {}


def _ask(ctx: ProfileContext, app: "DashboardApp", params: dict[str, object]) -> Json:
    hello = app.actions.hello(ctx.paths)
    methods = cast("list[str]", hello.get("methods", [])) if hello else []
    reason: str | None = None
    if hello is None:
        found = no_daemon_reason(ctx.paths)
        reason = "daemon_no_ui_socket" if found == NO_UI_SOCKET else "daemon_down"
    elif "ui.action" not in methods:
        reason = "daemon_actions_off"
    elif "ui.promotion" not in methods:
        reason = "daemon_too_old"
    if reason is None:
        try:
            return _clean(app.actions.promotion(ctx.paths, params))
        except DaemonActionError as exc:
            reason = "daemon_down" if exc.code == "daemon_unavailable" else exc.code
    return unavailable_json(ctx.name, reason, ctx.config.mode)


def _clean(value: Any, key: str = "") -> Any:
    """Teks dari daemon disensor ulang; kode/enum dibiarkan apa adanya."""
    if isinstance(value, dict):
        items = cast("dict[str, Any]", value)
        return {k: _clean(v, k) for k, v in items.items()}
    if isinstance(value, list):
        return [_clean(v, key) for v in cast("list[Any]", value)]
    if isinstance(value, str) and key not in _KEEP_RAW:
        return safe_text(value)
    return value


# --- riwayat ----------------------------------------------------------------------------------

_COLUMNS = (
    "rowid, at, id, event, from_mode, to_mode, stage_id, actor, source, login, action_id, code,"
    " detail, failed, not_before, expires_at, backup"
)


def _failed(raw: object) -> list[str]:
    try:
        value: object = json.loads(str(raw)) if raw else []
    except ValueError:
        return []
    return [str(v) for v in cast("list[object]", value)] if isinstance(value, list) else []


def _event(row: Row) -> Json:
    _rowid, at, eid, event, from_mode, to_mode, stage, actor, source, login, action = row[:11]
    code, detail, failed, not_before, expires, backup = row[11:]
    return {
        "id": str(eid), "at": iso(str(at)), "event": str(event), "from_mode": text(from_mode),
        "to_mode": text(to_mode), "stage_id": text(stage), "actor": safe_text(actor),
        "source": str(source), "login": text(login), "action_id": text(action),
        "code": text(code), "detail": safe_text(detail), "failed": _failed(failed),
        "not_before": iso(text(not_before)), "expires_at": iso(text(expires)),
        "backup": text(backup),
    }  # fmt: skip


def history(ctx: ProfileContext) -> Result:
    scope = "promotion_history"
    limit = ctx.query.limit()
    where, params = "", list[object]()
    cursor = ctx.query.get("cursor")
    if cursor is not None:
        where = " WHERE (at, rowid) < (?, ?)"
        params.extend(decode_cursor(scope, cursor, shape="si"))
    sql = (f"SELECT {_COLUMNS} FROM promotion_events{where}"  # noqa: S608 - kolom tetap
           " ORDER BY at DESC, rowid DESC LIMIT ?")  # fmt: skip
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = conn.execute(sql, (*params, limit + 1)).fetchall()
    page = paginate(scope, rows, limit=limit, key=lambda r: (str(r[1]), int(cast("int", r[0]))))
    return [_event(r) for r in page.items], page.meta()
