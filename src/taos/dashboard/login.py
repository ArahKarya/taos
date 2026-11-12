"""`POST /api/v1/login` dan `/logout` (U1): satu-satunya route non-GET, hanya mengurus sesi.

Penjaga: same-origin (Fetch Metadata + `Origin` harus sama dengan scheme+Host permintaan), body
JSON <= 4096 byte dengan Content-Length wajib, token salah dihitung ke pembatas percobaan gagal
yang sama dengan `?token=`/Bearer. Token tidak pernah masuk log atau jawaban.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from typing import TYPE_CHECKING, cast

from taos.dashboard.apijson import ApiError, ok_body
from taos.dashboard.httpresp import (
    Response,
    api_error,
    clear_cookie,
    json_response,
    session_cookie,
)

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

MAX_BODY = 4096
_LENGTH = re.compile(r"[0-9]{1,9}")


@dataclass(frozen=True)
class PostRequest:
    headers: Message
    client: str
    scheme: str
    cookie_session: str | None
    read_body: Callable[[int], bytes]


def same_origin(headers: Message, scheme: str, *, script_ok: bool = False) -> bool:
    """POST hanya dari origin dashboard ini sendiri (dasar aksi tulis tahap berikutnya, B58).

    `Origin` WAJIB dan harus persis scheme + Host (termasuk port) permintaan ini; `same-site`
    tidak cukup. Tanpa `Origin` hanya skrip yang membawa `Authorization: Bearer` (mode token)
    yang diterima: browser korban tidak pernah mengirim header itu ke situs lain.
    """
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site and site != "same-origin":
        return False
    origin = headers.get("Origin")
    if origin is None:
        return script_ok and (headers.get("Authorization") or "").lower().startswith("bearer ")
    host = (headers.get("Host") or "").strip().lower()
    return bool(host) and origin.strip().lower() == f"{scheme}://{host}"


def _json_type(headers: Message) -> bool:
    return (headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json"


def _forbidden() -> ApiError:
    return ApiError(403, "forbidden", "cross-site requests are refused")


def _body(request: PostRequest) -> bytes:
    if request.headers.get("Transfer-Encoding"):
        raise ApiError(400, "bad_request", "chunked bodies are not accepted")
    raw = request.headers.get("Content-Length")
    if raw is None or not _LENGTH.fullmatch(raw.strip()):
        raise ApiError(400, "bad_request", "Content-Length is required")
    length = int(raw.strip())
    if length > MAX_BODY:
        raise ApiError(413, "payload_too_large", f"body larger than {MAX_BODY} bytes")
    content_type = (request.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise ApiError(415, "unsupported_media_type", "body must be application/json")
    return request.read_body(length)


def _token(raw: bytes) -> str:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ApiError(400, "bad_request", "body is not valid JSON") from None
    token = cast("dict[str, object]", value).get("token") if isinstance(value, dict) else None
    if not isinstance(token, str) or not token:
        raise ApiError(400, "bad_request", 'body must be {"token": "..."}')
    return token


def login(app: "DashboardApp", request: PostRequest) -> Response:
    if not same_origin(request.headers, request.scheme, script_ok=not app.tailnet):
        return api_error(_forbidden())
    if app.tailnet:
        return api_error(ApiError(409, "login_not_used", "login is not used in tailnet mode"))
    if app.auth.blocked(request.client):
        return api_error(ApiError(429, "rate_limited", "too many failed attempts"),
                         ("Retry-After", "300"))  # fmt: skip
    try:
        token = _token(_body(request))
    except ApiError as exc:
        return api_error(exc)
    found = app.auth.check_token(token, request.client).profiles  # gagal = dihitung pembatas
    if not found:
        return api_error(ApiError(401, "unauthorized", "unauthorized"),
                         ("WWW-Authenticate", 'Bearer realm="taos"'))  # fmt: skip
    earlier = app.auth.check_session(request.cookie_session) if request.cookie_session else ()
    merged = tuple(dict.fromkeys((*earlier, *found)))
    session = app.auth.new_session(merged)
    if request.cookie_session:
        app.auth.drop_session(request.cookie_session)
    visible = [p for p in app.profiles if p in merged]
    body = ok_body({"profiles": visible}, now=app.clock())
    cookie = ("Set-Cookie", session_cookie(session, secure=app.tls is not None))
    return json_response(200, body, cookie)


def logout(app: "DashboardApp", request: PostRequest) -> Response:
    if not same_origin(request.headers, request.scheme, script_ok=not app.tailnet):
        return api_error(_forbidden())
    if not _json_type(request.headers):
        return api_error(
            ApiError(415, "unsupported_media_type", "send Content-Type: application/json")
        )
    if request.cookie_session:
        app.auth.drop_session(request.cookie_session)
    body = ok_body({"logged_out": True}, now=app.clock())
    return json_response(200, body, ("Set-Cookie", clear_cookie(secure=app.tls is not None)))
