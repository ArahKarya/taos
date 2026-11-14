"""`/profiles/{p}/activity` (Monitor Live): cincin aktivitas daemon + jadwal berikutnya.

Aktivitas hanya dipegang daemon (memori, `taos.obs.activity`); dashboard memintanya lewat metode
baca `activity` di socket UI, dengan kursor `[boot, seq]` (buram, terikat endpoint). Daemon yang
restart punya `boot` baru: jawaban `reset: true` dan klien membuang aliran lamanya.

Setiap event divalidasi ulang di sini (`clean_event`): yang terkirim ke browser hanya kind,
nama/status berbentuk kode, angka, dan atribut dari allowlist. Daemon mati = 200 dengan
`daemon.available: false` dan kode alasan (bukan teks): jadwal dari state.db tetap tampil.
"""

import sqlite3
from typing import Any

from taos.dashboard.api_journal import Json, Result, Row, text
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import ApiError, iso
from taos.dashboard.daemon import DAEMON_DOWN, NO_UI_SOCKET, DaemonReader, DaemonReadError
from taos.dashboard.paging import decode_cursor, encode_cursor
from taos.obs.activity import MAX_RUNNING, clean_event, code

ACTIVITY_TTL_S = 1.0
DEFAULT_LIMIT = 100
MAX_LIMIT = 200
MAX_SCHEDULE = 20
_SCOPE = "activity"
_SCHEDULE = (
    "SELECT j.name, j.schedule, j.next_run_at, (SELECT r.status FROM scheduler_runs r"
    " WHERE r.job = j.name ORDER BY r.slot DESC LIMIT 1) FROM scheduler_jobs j"
    " WHERE j.next_run_at IS NOT NULL ORDER BY j.next_run_at, j.name LIMIT ?"
)


def activity(ctx: ProfileContext, daemon: DaemonReader) -> Result:
    limit = ctx.query.limit(default=DEFAULT_LIMIT, maximum=MAX_LIMIT)
    params: dict[str, object] = {"limit": limit}
    cursor = ctx.query.get("cursor")
    if cursor is not None:
        boot, after = decode_cursor(_SCOPE, cursor, shape="si")
        params.update(boot=boot, after=after)
    schedule = _schedule(ctx)
    try:
        raw = daemon.read(ctx.paths, "activity", params, ttl_s=ACTIVITY_TTL_S)
    except DaemonReadError as exc:
        return _offline(schedule, _reason(str(exc)), cursor), {}
    return _online(raw, schedule, cursor), {}


def _online(raw: dict[str, Any], schedule: list[Json], cursor: str | None) -> Json:
    boot = code(raw.get("boot"))
    last = raw.get("last")
    if boot is None or isinstance(last, bool) or not isinstance(last, int) or last < 0:
        return _offline(schedule, "daemon_unreadable", cursor)
    events = [e for e in (clean_event(x) for x in _items(raw, "events")) if e is not None]
    running = [e for e in (clean_event(x) for x in _items(raw, "running")) if e is not None]
    capacity = raw.get("capacity")
    return {
        "boot": boot,
        "cursor": encode_cursor(_SCOPE, [boot, _seq(events, last)]),
        "reset": raw.get("reset") is True,
        "gap": raw.get("gap") is True,
        "more": raw.get("more") is True,
        "capacity": capacity if isinstance(capacity, int) and not isinstance(capacity, bool) else 0,
        "daemon": {"available": True, "code": None},
        "events": events,
        "running": running[:MAX_RUNNING],
        "schedule": schedule,
    }


def _seq(events: list[Json], last: int) -> int:
    """Kursor = seq terakhir yang TERKIRIM (halaman terbatas: sisanya diambil berikutnya)."""
    sent = [e["seq"] for e in events if isinstance(e["seq"], int)]
    return max(sent) if sent else last


def _offline(schedule: list[Json], reason: str, cursor: str | None) -> Json:
    return {
        "boot": None, "cursor": cursor, "reset": False, "gap": False, "more": False,
        "capacity": 0, "daemon": {"available": False, "code": reason}, "events": [],
        "running": [], "schedule": schedule,
    }  # fmt: skip


def _reason(message: str) -> str:
    if message.startswith(DAEMON_DOWN):
        return "daemon_down"
    if message.startswith(NO_UI_SOCKET):
        return "no_ui_socket"
    return "daemon_unavailable"


def _items(raw: dict[str, Any], key: str) -> list[object]:
    found = raw.get(key)
    return list(found[:MAX_LIMIT]) if isinstance(found, list) else []  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]


def _schedule(ctx: ProfileContext) -> list[Json]:
    try:
        with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
            rows: list[Row] = conn.execute(_SCHEDULE, (MAX_SCHEDULE,)).fetchall()
    except (ApiError, sqlite3.Error):
        return []  # state.db belum ada/sibuk: aliran aktivitas tetap tampil
    return [_job(r) for r in rows]


def _job(row: Row) -> Json:
    name, schedule, next_run, status = row
    return {
        "name": code(str(name)) or "job",
        "schedule": str(schedule)[:64],
        "next_run_at": iso(text(next_run)),
        "last_status": code(text(status)),
    }
