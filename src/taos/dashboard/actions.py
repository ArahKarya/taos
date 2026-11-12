"""`POST /api/v1/profiles/{p}/actions/<name>` (U3, B60): pemeriksaan dashboard lalu daemon.

Urutan (docs/specs/U3-ui-api.md §3): profil terlihat (404, tidak dicatat) -> `Origin` same-origin
-> header `X-TAOS-Action: 1` -> JSON <= 8 KiB -> identitas whois + `can_act` -> batas laju per
login -> validasi body (skema yang sama dengan daemon) -> daemon lewat `rpc-ui.sock`. Setiap
penolakan sesudah langkah profil dicatat lewat `ui.refusal` (maks. 20/menit per peer).

Dashboard tidak mengeksekusi apa pun: ia hanya meneruskan. Daemon memeriksa ulang semuanya.
"""

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from typing import TYPE_CHECKING, Any, cast

from taos.config.profile import ProfileError, profile_paths
from taos.dashboard.apijson import ApiError, ok_body
from taos.dashboard.daemon import DaemonActionError
from taos.dashboard.httpresp import Response, api_error, json_response
from taos.dashboard.identity import Actor
from taos.dashboard.login import same_origin
from taos.webactions.schema import MAX_BODY, MAX_BODY_FOR, SPECS, ValidationError, validate

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

_log = logging.getLogger("taos.dashboard")
ACTION_PATH = re.compile(r"^/api/v1/profiles/([^/]{1,64})/actions/([a-z-]{1,32})$")
ACTION_HEADER = "X-TAOS-Action"
_LENGTH = re.compile(r"[0-9]{1,9}")
# Kode daemon yang punya status HTTP sendiri (bukan 409 `refused` biasa).
_DAEMON_CODES = {
    "idempotency_conflict": 409, "in_progress": 409, "rate_limited": 429,
    "bad_request": 400, "confirm_mismatch": 400, "reason_required": 400,
    "mode_not_allowed": 400, "span_too_large": 400, "bad_secret_format": 400,
    "too_large": 400,
}  # fmt: skip
_IDENTITY_CODES = frozenset({
    "token_mode", "identity_unavailable", "tagged_node", "no_operators_configured",
    "not_operator", "node_not_allowed", "not_privilege_separated", "local_peer",
})  # fmt: skip


@dataclass(frozen=True)
class ActionRequest:
    headers: Message
    peer: str
    port: int
    scheme: str
    read_body: Callable[[int], bytes]
    local: str | None = None  # alamat socket dashboard sendiri (L2: peer = alamat ini = lokal)


def is_action_path(path: str) -> bool:
    return ACTION_PATH.match(path) is not None


def handle_action(app: "DashboardApp", path: str, request: ActionRequest) -> Response:
    match = ACTION_PATH.match(path)
    if match is None or match.group(1) not in app.profiles:
        return api_error(ApiError(404, "not_found", "not found"))
    profile, name = match.group(1), match.group(2)
    if not app.tailnet:
        # Mode token: aksi tulis mati (U3). Tanpa identitas, tidak dicatat (hindari banjir).
        return api_error(ApiError(403, "token_mode", "actions are disabled in token mode"))
    actor = app.actor(request.peer, request.port, local=request.local, write=True)
    try:
        body = checked_body(request, MAX_BODY_FOR.get(name, MAX_BODY))
        params = _authorized(app, actor, profile, name, body)
    except ApiError as exc:
        _record_refusal(app, profile, name, actor, exc)
        return api_error(exc)
    return _forward(app, profile, name, params)


def checked_body(request: ActionRequest, limit: int = MAX_BODY) -> dict[str, object]:
    """Langkah 3-5 U3 §3 (dipakai juga `POST strategies/validate`, U4b)."""
    if not same_origin(request.headers, request.scheme):
        raise ApiError(403, "forbidden", "cross-site requests are refused")
    if (request.headers.get(ACTION_HEADER) or "").strip() != "1":
        raise ApiError(403, "missing_action_header", f"{ACTION_HEADER}: 1 header is required")
    if request.headers.get("Transfer-Encoding"):
        raise ApiError(400, "bad_request", "chunked bodies are not accepted")
    content_type = (request.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise ApiError(415, "unsupported_media_type", "body must be application/json")
    raw = request.headers.get("Content-Length")
    if raw is None or not _LENGTH.fullmatch(raw.strip()):
        raise ApiError(400, "bad_request", "Content-Length is required")
    if int(raw) > limit:
        raise ApiError(413, "payload_too_large", f"body larger than {limit} bytes")
    try:
        value = json.loads(request.read_body(int(raw)).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ApiError(400, "bad_request", "body is not valid JSON") from None
    if not isinstance(value, dict):
        raise ApiError(400, "bad_request", "body must be a JSON object")
    return {str(k): v for k, v in cast("dict[object, object]", value).items()}


def _authorized(
    app: "DashboardApp", actor: Actor, profile: str, name: str, body: dict[str, object]
) -> dict[str, object]:
    spec = SPECS.get(name)
    if spec is None:
        raise ApiError(404, "not_found", "unknown action")
    if not actor.can_act:
        raise ApiError(403, actor.reason or "forbidden", "this identity may not perform actions")
    retry = app.limiter.allow(actor.login or actor.peer, spec.klass)
    if retry is not None:
        raise ApiError(429, "rate_limited", "too many actions",
                       (("Retry-After", str(retry)),))  # fmt: skip
    try:
        validate(name, body, profile)
    except ValidationError as exc:
        raise ApiError(400, exc.code, exc.message) from None
    return {"action": name, "identity": actor.json(), "peer": actor.peer, "body": body}


def _forward(app: "DashboardApp", profile: str, name: str, params: dict[str, object]) -> Response:
    try:
        reply = app.actions.act(profile_paths(profile), name, params)
    except ProfileError:
        return api_error(ApiError(404, "not_found", "not found"))
    except DaemonActionError as exc:
        status = 409 if exc.code == "busy" else 503
        return api_error(ApiError(status, exc.code, exc.message))
    return _reply(app, reply)


def _reply(app: "DashboardApp", reply: dict[str, Any]) -> Response:
    raw_result: object = reply.get("result")
    result = cast("dict[str, object]", raw_result) if isinstance(raw_result, dict) else {}
    data: dict[str, object] = {
        "action_id": reply.get("action_id"), "status": reply.get("status"),
        "result_code": reply.get("result_code"), "replayed": bool(reply.get("replayed")),
        "result": result,
    }  # fmt: skip
    if data["status"] != "refused":
        return json_response(200, ok_body(data, now=app.clock()))
    code = str(data["result_code"])
    message = str(reply.get("message") or "refused")
    if code in _DAEMON_CODES or code in _IDENTITY_CODES:
        status = _DAEMON_CODES.get(code, 403)
        detail: dict[str, object] = {"code": code, "message": message,
                                      "action_id": data["action_id"]}  # fmt: skip
        return json_response(status, {"ok": False, "error": detail})
    error: dict[str, object] = {
        "code": "refused", "message": message, "action_id": data["action_id"], "result_code": code,
    }  # fmt: skip
    return json_response(409, {"ok": False, "error": error})


def _record_refusal(
    app: "DashboardApp", profile: str, name: str, actor: Actor, error: ApiError
) -> None:
    _log.warning("web action %s refused (%s) from %s", name, error.code, actor.peer)
    if app.refusal_limiter.allow(f"refusal:{actor.peer}", "control") is not None:
        return
    try:
        paths = profile_paths(profile)
    except ProfileError:
        return
    app.actions.refusal(paths, {
        "action": name if name in SPECS else "-", "identity": actor.json(), "peer": actor.peer,
        "result_code": error.code, "detail": error.message,
    })  # fmt: skip
