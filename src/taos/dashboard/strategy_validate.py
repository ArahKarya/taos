"""`POST /api/v1/profiles/{p}/strategies/validate` (U4b, B62): validasi SKILL.md tanpa menyimpan.

Aturan CSRF sama dengan aksi U3 (`Origin` same-origin, `X-TAOS-Action: 1`, JSON, `Content-Length`,
body <= 64 KiB) tetapi tidak butuh `can_act`: tidak ada yang ditulis dan tidak dicatat. Parser,
skema, dan dry-run aktivasi sama dengan daemon (`skills.source_check`); config dari `config.yaml`
profil (daemon memakai config yang dimuatnya saat simpan/aktivasi, dan daemon yang menentukan).
"""

import re
from typing import TYPE_CHECKING

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, profile_paths
from taos.config.schema import TaosConfig
from taos.dashboard.actions import ActionRequest, checked_body
from taos.dashboard.apijson import ApiError, ok_body
from taos.dashboard.httpresp import Response, api_error, json_response
from taos.skills.source_check import check_source, current_status, edit_mode, raw_field
from taos.skills.strategy_file import FileRefused, read_live

if TYPE_CHECKING:
    from pathlib import Path

    from taos.dashboard.app import DashboardApp

VALIDATE_PATH = re.compile(r"^/api/v1/profiles/([^/]{1,64})/strategies/validate$")
MAX_BODY = 64 * 1024
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def is_validate_path(path: str) -> bool:
    return VALIDATE_PATH.match(path) is not None


def handle_validate(app: "DashboardApp", path: str, request: ActionRequest) -> Response:
    match = VALIDATE_PATH.match(path)
    if match is None or match.group(1) not in app.profiles:
        return api_error(ApiError(404, "not_found", "not found"))
    if not app.tailnet:
        return api_error(ApiError(403, "token_mode", "the editor is disabled in token mode"))
    try:
        body = checked_body(request, MAX_BODY)
        retry = app.limiter.allow(f"validate:{request.peer}", "validate")
        if retry is not None:
            raise ApiError(429, "rate_limited", "too many validations",
                           (("Retry-After", str(retry)),))  # fmt: skip
        content, name = _fields(body)
        data = validate(match.group(1), content, name)
    except ApiError as exc:
        return api_error(exc)
    return json_response(200, ok_body(data, now=app.clock()))


def _fields(body: dict[str, object]) -> tuple[str, str | None]:
    unknown = sorted(set(body) - {"content", "name"})
    if unknown:
        raise ApiError(400, "bad_request", f"unknown keys: {', '.join(unknown)[:200]}")
    content, name = body.get("content"), body.get("name")
    if not isinstance(content, str):
        raise ApiError(400, "bad_request", "content must be the SKILL.md text")
    if name is not None and (not isinstance(name, str) or not _NAME.fullmatch(name)):
        raise ApiError(400, "bad_request", "name is not a valid strategy name")
    return content, name


def _config(profile: str) -> TaosConfig | None:
    try:
        return load_config(profile_paths(profile).config)
    except (ConfigError, ProfileError, OSError):
        return None


def validate(profile: str, content: str, name: str | None) -> dict[str, object]:
    folder = name or raw_field(content, "name") or "-"
    checked = check_source(content, folder, _config(profile))
    spec = checked.strategy.spec if checked.strategy is not None else None
    parsed = None if spec is None else {
        "name": spec.name, "status": spec.status, "created_by": spec.created_by,
        "version": spec.version,
    }  # fmt: skip
    return {
        "valid": checked.valid, "sha256": checked.sha256, "bytes": checked.size,
        "errors": [p.json() for p in checked.errors], "notes": list(checked.notes),
        "parsed": parsed, "save": None if name is None else _save_mode(profile, name),
    }  # fmt: skip


def _save_mode(profile: str, name: str) -> dict[str, object]:
    try:
        skills: Path = profile_paths(profile).skills
        live = read_live(skills, name)
        mode, reason = edit_mode(current_status(live.text, name))
    except FileRefused as exc:
        mode, reason = ("new", None) if exc.code == "unknown_strategy" else ("refused", exc.code)
    except (ProfileError, OSError):
        mode, reason = "refused", "unavailable"
    return {"mode": mode, "reason": reason}
