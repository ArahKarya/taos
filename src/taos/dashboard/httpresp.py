"""Jawaban HTTP dashboard: header keamanan, cookie sesi, dan jawaban JSON API v1."""

from dataclasses import dataclass
from http import HTTPStatus

from taos.dashboard.apijson import JSON_TYPE, ApiError, dumps, error_body
from taos.dashboard.auth import SESSION_COOKIE

SESSION_MAX_AGE = 43200
# Halaman lama `/` dan JSON API: tidak ada sumber apa pun selain style inline halaman lama.
PAGE_SECURITY = (
    ("Content-Security-Policy",
     "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';"
     " frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cache-Control", "no-store"),
)  # fmt: skip
# SPA ter-bundle (U1): semua dari origin sendiri, tanpa skrip/style inline, tanpa CDN.
APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;"
    " font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none';"
    " form-action 'self'; frame-ancestors 'none'"
)
APP_SECURITY = (
    ("Content-Security-Policy", APP_CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
)
# HSTS sederhana (hanya dengan TLS): tanpa includeSubDomains/preload, nama tailnet bukan milik kita.
HSTS = ("Strict-Transport-Security", "max-age=86400")


@dataclass(frozen=True)
class Response:
    status: HTTPStatus | int
    body: bytes = b""
    content_type: str = "text/plain; charset=utf-8"
    headers: tuple[tuple[str, str], ...] = ()
    security: tuple[tuple[str, str], ...] = PAGE_SECURITY


def text(status: HTTPStatus | int, body: str, *headers: tuple[str, str]) -> Response:
    return Response(status, body.encode("utf-8"), headers=headers)


def json_response(status: int, body: object, *headers: tuple[str, str]) -> Response:
    return Response(status, dumps(body), JSON_TYPE, headers=headers)


def api_error(error: ApiError, *headers: tuple[str, str]) -> Response:
    return json_response(error.status, error_body(error), *error.headers, *headers)


def session_cookie(session: str, *, secure: bool) -> str:
    flags = "; Secure" if secure else ""
    return (
        f"{SESSION_COOKIE}={session}; HttpOnly; SameSite=Strict; Path=/;"
        f" Max-Age={SESSION_MAX_AGE}{flags}"
    )


def clear_cookie(*, secure: bool) -> str:
    flags = "; Secure" if secure else ""
    return f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0{flags}"
