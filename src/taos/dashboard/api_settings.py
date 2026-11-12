"""Bacaan U4a (B61): `GET .../settings` dan `GET .../secrets`.

Dashboard hanya MEMBACA `config.yaml` (0640) dan state.db (`mode=ro`); yang hanya diketahui daemon
(hash config berjalan, rahasia di-set atau tidak) datang dari `ui.config` — boolean saja. Nilai
rahasia tidak pernah sampai ke proses ini.
"""

import hashlib
import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from pydantic import ValidationError

from taos.config.loader import ConfigError, config_hash, parse_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.dashboard.api_journal import Json, Result
from taos.dashboard.apictx import open_db, unavailable
from taos.dashboard.apijson import ApiError, iso, safe_text
from taos.dashboard.daemon import NO_UI_SOCKET, no_daemon_reason
from taos.settings.fields import (
    CLI_ONLY,
    DELAY_MODES,
    FIELDS,
    LOOSEN_DELAY_S,
    SECTIONS,
    FieldSpec,
    bounds,
    current_value,
    default_value,
    schema_field,
    venue_specs,
)
from taos.settings.secretfmt import FEATURES, FORMATS
from taos.settings.yamltext import load_raw

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

NOT_FOUND = ApiError(404, "not_found", "not found")
MAX_ISSUES = 50


def _paths(name: str) -> ProfilePaths:
    try:
        return profile_paths(name)
    except ProfileError:
        raise NOT_FOUND from None


def _daemon(app: "DashboardApp", paths: ProfilePaths) -> tuple[str, dict[str, Any] | None]:
    info = app.actions.config(paths)
    if info is not None:
        return "up", info
    return ("no_ui_socket" if no_daemon_reason(paths) == NO_UI_SOCKET else "down"), None


def _read(paths: ProfilePaths) -> tuple[bytes, datetime]:
    try:
        data = paths.config.read_bytes()
        stat = paths.config.stat()
    except OSError as exc:
        raise unavailable(f"config.yaml is not readable: {exc.strerror}") from None
    return data, datetime.fromtimestamp(stat.st_mtime).astimezone()


def _parse(text: str) -> tuple[TaosConfig | None, list[Json]]:
    try:
        return parse_config(text), []
    except ConfigError as exc:
        issues: list[Json] = [
            {"field": i.field, "message": safe_text(i.reason[:300])} for i in exc.issues
        ]
        issues = issues or [{"field": "(root)", "message": safe_text(str(exc)[:300])}]
    try:  # kombinasi saja yang gagal: nilai tetap dari skema
        config: TaosConfig | None = TaosConfig.model_validate(load_raw(text))
    except (ConfigError, ValidationError, ValueError):
        config = None
    return config, issues[:MAX_ISSUES]


# --- settings ---------------------------------------------------------------------------------


def settings(app: "DashboardApp", name: str, now: datetime) -> Result:
    paths = _paths(name)
    data, modified = _read(paths)
    text = data.decode("utf-8", errors="replace")
    config, issues = _parse(text)
    daemon, info = _daemon(app, paths)
    file_config_hash = config_hash(config) if config is not None and not issues else None
    running_hash = str(info["config_hash"]) if info and info.get("config_hash") else None
    mode = config.mode if config is not None else "unknown"
    staged, recovery, available = _state(paths, now)
    reason = _delay_reason(info, mode)
    result: Json = {
        "mode": mode,
        "file": {"config_hash": file_config_hash, "file_hash": hashlib.sha256(data).hexdigest(),
                 "modified_at": iso(modified), "valid": not issues, "issues": issues,
                 "comments_preserved": False},
        "running": {"daemon": daemon, "config_hash": running_hash,
                    "mode": _running_mode(info),
                    "started_at": iso(cast("str | None", info.get("started_at"))) if info else None,
                    "restart_required": None if running_hash is None
                    else running_hash != file_config_hash},
        "loosen_delay_s": LOOSEN_DELAY_S,
        "delay_applies": reason is not None,
        "delay_reason": reason,
        "staged_available": available,
        "sections": _sections(config, _in_file(text)),
        "staged": staged,
        "recovery": recovery,
        "cli_only": list(CLI_ONLY),
    }  # fmt: skip
    return result, {}


_MODE = re.compile(r"[a-z_]{1,20}")
DELAY_REASONS = frozenset({"file_mode_live", "running_mode_live", "promotion_stage_open",
                           "promotion_stage_unknown"})  # fmt: skip


def _running_mode(info: dict[str, Any] | None) -> str | None:
    found = info.get("running_mode") if info else None
    return found if isinstance(found, str) and _MODE.fullmatch(found) else None


def _delay_reason(info: dict[str, Any] | None, file_mode: str) -> str | None:
    """Review M2: alasan dari DAEMON (aturan yang sama dengan `settings-apply`). Daemon tidak
    bisa ditanya (atau versi lama tanpa kunci ini): hanya mode berkas yang diketahui."""
    if info is not None and "delay_reason" in info:
        found = info.get("delay_reason")
        if found is None:
            return None
        return found if found in DELAY_REASONS else "promotion_stage_unknown"  # fail-closed
    return "file_mode_live" if file_mode in DELAY_MODES else None


def _in_file(text: str) -> set[str]:
    try:
        raw = load_raw(text)
    except ConfigError:
        return set()
    found: set[str] = set()

    def walk(node: dict[str, Any], prefix: str) -> None:
        for key, value in node.items():
            path = f"{prefix}{key}"
            found.add(path)
            if isinstance(value, dict):
                walk(cast("dict[str, Any]", value), f"{path}.")

    walk(raw, "")
    return found


def _sections(config: TaosConfig | None, in_file: set[str]) -> list[Json]:
    specs: list[FieldSpec] = [*FIELDS, *(venue_specs(config) if config is not None else ())]
    out: list[Json] = []
    for key, title in SECTIONS:
        fields = [_field(s, config, in_file) for s in specs if s.section == key]
        if fields:
            out.append({"key": key, "title": title, "fields": fields})
    return out


def _json(value: object) -> object:
    if isinstance(value, tuple):
        return [_json(v) for v in cast("tuple[object, ...]", value)]
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    if isinstance(value, list):
        return [_json(v) for v in cast("list[object]", value)]
    return format(cast("Any", value).normalize(), "f")  # Decimal


def _field(spec: FieldSpec, config: TaosConfig | None, in_file: set[str]) -> Json:
    low, high = bounds(spec)
    default = _json(default_value(spec))
    value = _json(current_value(config, spec)) if config is not None else None
    return {
        "path": spec.path, "label": spec.label, "kind": spec.kind, "unit": spec.unit,
        "min": _json(low), "max": _json(high), "choices": list(spec.choices or []) or None,
        "description": spec_description(spec), "direction": spec.direction,
        "limit_kind": spec.limit_kind, "apply": "restart", "value": value, "default": default,
        "in_file": spec.path in in_file,
    }  # fmt: skip


def spec_description(spec: FieldSpec) -> str:
    return schema_field(spec.path).description or ""


def _state(paths: ProfilePaths, now: datetime) -> tuple[list[Json], Json | None, bool]:
    try:
        with open_db(paths.state_db, "state", 2.0) as conn:
            return _staged(conn, now), _recovery(conn), True
    except (ApiError, sqlite3.Error):
        return [], None, False


def _staged(conn: sqlite3.Connection, now: datetime) -> list[Json]:
    rows = conn.execute(
        "SELECT id, path, op, value, old, login, action_id, created_at, due_at"
        " FROM settings_staged WHERE status = 'pending' ORDER BY due_at, id LIMIT 100"
    ).fetchall()
    out: list[Json] = []
    for sid, path, op, value, old, login, action_id, created, due in rows:
        remaining = max(0, int((datetime.fromisoformat(due) - now).total_seconds()))
        out.append({"id": sid, "path": path, "op": op, "value": json.loads(value),
                    "old": json.loads(old) if old else None, "login": login,
                    "action_id": action_id, "created_at": iso(created), "due_at": iso(due),
                    "remaining_s": remaining})  # fmt: skip
    return out


def _recovery(conn: sqlite3.Connection) -> Json | None:
    row = conn.execute(
        "SELECT created_at, detail, backup, old_file_hash FROM settings_changes"
        " WHERE kind = 'config_rolled_back' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    return {"at": iso(row[0]), "reason": safe_text(row[1]), "restored_backup": safe_text(row[2]),
            "failed_hash": row[3]}  # fmt: skip


# --- secrets ----------------------------------------------------------------------------------


def secrets_status(app: "DashboardApp", name: str) -> Result:
    paths = _paths(name)
    daemon, info = _daemon(app, paths)
    flags = cast("dict[str, object]", info.get("secrets") or {}) if info else {}
    required = cast("list[object]", info.get("required") or []) if info else None
    changed = _changed(paths)
    items: list[Json] = [
        {"name": n, "set": bool(flags.get(n)) if info else None, "changed_at": changed.get(n),
         "required": None if required is None else n in required,
         "features": list(FEATURES.get(n, ())), "format": FORMATS.get(n, "token")}
        for n in FORMATS
    ]  # fmt: skip
    restart = bool(info.get("env_restart_required")) if info else None
    return {"daemon": daemon, "restart_required": restart, "items": items}, {}


def _changed(paths: ProfilePaths) -> dict[str, str | None]:
    try:
        with open_db(paths.state_db, "state", 2.0) as conn:
            rows: Sequence[tuple[Any, ...]] = conn.execute(
                "SELECT secret, MAX(created_at) FROM settings_changes WHERE secret IS NOT NULL"
                " GROUP BY secret"
            ).fetchall()
    except (ApiError, sqlite3.Error):
        return {}
    return {str(r[0]): iso(r[1]) for r in rows}
