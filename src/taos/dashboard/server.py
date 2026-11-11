"""Server HTTP stdlib dashboard (B46): hanya GET/HEAD, setiap metode lain 405.

Tidak ada route yang menulis: handler hanya membaca journal lewat koneksi `mode=ro`
(`taos.dashboard.readonly`). Token di URL tidak pernah masuk log akses. Koneksi lambat dibatasi
timeout per socket dan jumlah koneksi serentak (review #138 M1).
"""

import contextlib
import http.client
import re
import socket
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import parse_qs, urlsplit

from taos.dashboard.app import DashboardApp
from taos.dashboard.auth import SESSION_COOKIE
from taos.dashboard.guards import MAX_HEADER_BYTES, MAX_REQUEST_LINE, cross_site, host_allowed
from taos.dashboard.render import render_page, session_expired_page, summary_json
from taos.obs.logging import redact

__all__ = ["DashboardApp", "DashboardHandler", "make_server"]

PAGE = "/"
SUMMARY = "/api/summary.json"
ALLOWED = "GET, HEAD"
_SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';"
     " frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)  # fmt: skip
_TOKEN_IN_TEXT = re.compile(r"token=[^&\s\"]*")
_CLEAR_COOKIE = f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"


@dataclass(frozen=True)
class _Response:
    status: HTTPStatus
    body: bytes = b""
    content_type: str = "text/plain; charset=utf-8"
    headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _Credentials:
    profiles: tuple[str, ...]
    stale_cookie: bool = False


def _text(status: HTTPStatus, text: str, *headers: tuple[str, str]) -> _Response:
    return _Response(status, text.encode("utf-8"), headers=headers)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "taos-dashboard"
    sys_version = ""
    app: DashboardApp  # diisi subclass dari `make_server`
    bound_host: str
    raw_requestline: bytes

    def do_GET(self) -> None:
        self._send(self._handle(), head=False)

    def do_HEAD(self) -> None:
        self._send(self._handle(), head=True)

    def __getattr__(self, name: str) -> Callable[[], None]:
        # BaseHTTPRequestHandler mencari `do_<METODE>`: semua metode selain GET/HEAD -> 405.
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def _not_allowed(self) -> None:
        allow = ("Allow", ALLOWED)
        self._send(_text(HTTPStatus.METHOD_NOT_ALLOWED, "read-only dashboard\n", allow), head=False)

    def parse_request(self) -> bool:
        if len(self.raw_requestline) > MAX_REQUEST_LINE:
            # Baris tidak diparse: atribut yang dibaca send_error/log_request diisi aman.
            self.command, self.requestline = None, "(request line too long)"  # pyright: ignore[reportAttributeAccessIssue]
            self.request_version = "HTTP/1.0"  # default HTTP/0.9 akan menghapus baris status
            self._drain_headers()
            self.close_connection = True
            self.send_error(HTTPStatus.REQUEST_URI_TOO_LONG)
            return False
        if not super().parse_request():
            return False
        if sum(len(k) + len(v) for k, v in self.headers.items()) > MAX_HEADER_BYTES:
            self.close_connection = True
            self.send_error(HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE)
            return False
        return True

    def _drain_headers(self) -> None:
        # Header yang belum dibaca membuat close() mengirim RST dan klien kehilangan 414-nya.
        with contextlib.suppress(OSError, http.client.HTTPException):
            http.client.parse_headers(self.rfile)

    def _handle(self) -> _Response:
        if not host_allowed(self.headers.get("Host"), self.bound_host, self.app.allowed_hosts):
            return _text(HTTPStatus.MISDIRECTED_REQUEST, "host not allowed\n")
        if cross_site(self.headers.get("Sec-Fetch-Site")):
            return _text(HTTPStatus.FORBIDDEN, "cross-site requests are refused\n")
        client = self.client_address[0]
        if self.app.auth.blocked(client):
            retry = ("Retry-After", "300")
            return _text(HTTPStatus.TOO_MANY_REQUESTS, "too many failed attempts\n", retry)
        url = urlsplit(self.path)
        query_token = parse_qs(url.query).get("token", [None])[0]
        credentials = self._authenticate(client, query_token)
        if not credentials.profiles:
            return self._unauthorized(stale=credentials.stale_cookie)
        if query_token is not None:
            return self._login_redirect(url.path, credentials.profiles)
        return self._route(url.path, credentials.profiles)

    def _authenticate(self, client: str, query_token: str | None) -> _Credentials:
        header = self.headers.get("Authorization", "")
        if header:
            scheme, _, token = header.partition(" ")
            if scheme.lower() != "bearer":
                self.app.auth.record_failure(client)
                return _Credentials(())
            return _Credentials(self.app.auth.check_token(token.strip(), client).profiles)
        if query_token is not None:
            return _Credentials(self.app.auth.check_token(query_token, client).profiles)
        session = self._cookie()
        if session is None:
            return _Credentials(())
        # Cookie basi/asing bukan tebakan token (id sesi 256 bit): tidak dihitung gagal (L6).
        profiles = self.app.auth.check_session(session)
        return _Credentials(profiles, stale_cookie=not profiles)

    def _unauthorized(self, *, stale: bool) -> _Response:
        challenge = ("WWW-Authenticate", 'Bearer realm="taos"')
        if not stale:
            return _text(HTTPStatus.UNAUTHORIZED, "unauthorized\n", challenge)
        body = session_expired_page().encode("utf-8")
        headers = (challenge, ("Set-Cookie", _CLEAR_COOKIE))
        return _Response(HTTPStatus.UNAUTHORIZED, body, "text/html; charset=utf-8", headers)

    def _cookie(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            morsel = SimpleCookie(raw).get(SESSION_COOKIE)
        except CookieError:
            return None
        return morsel.value if morsel is not None and morsel.value else None

    def _login_redirect(self, path: str, profiles: tuple[str, ...]) -> _Response:
        # Token di URL ditukar dengan cookie sesi lalu dialihkan agar token hilang dari URL.
        # Sesi yang masih berlaku digabung: satu browser bisa memantau beberapa profil.
        existing = self._cookie()
        earlier = self.app.auth.check_session(existing) if existing else ()
        merged = tuple(dict.fromkeys((*earlier, *profiles)))
        session = self.app.auth.new_session(merged)
        cookie = f"{SESSION_COOKIE}={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200"
        target = path if path in {PAGE, SUMMARY} else PAGE
        return _Response(
            HTTPStatus.SEE_OTHER, headers=(("Location", target), ("Set-Cookie", cookie))
        )

    def _route(self, path: str, profiles: tuple[str, ...]) -> _Response:
        now = self.app.clock()
        if path == PAGE:
            html = render_page(self.app.views(profiles, now), now=now, refresh_s=self.app.refresh_s)
            return _Response(HTTPStatus.OK, html.encode("utf-8"), "text/html; charset=utf-8")
        if path == SUMMARY:
            body = summary_json(self.app.views(profiles, now), now=now)
            return _Response(HTTPStatus.OK, body, "application/json; charset=utf-8")
        return _text(HTTPStatus.NOT_FOUND, "not found\n")

    def _send(self, response: _Response, *, head: bool) -> None:
        self.send_response(response.status)
        for name, value in (*_SECURITY_HEADERS, *response.headers):
            self.send_header(name, value)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        if not head:
            self.wfile.write(response.body)

    def log_message(self, format: str, *args: object) -> None:
        # Baris permintaan memuat query: token dibuang sebelum apa pun ditulis.
        text = _TOKEN_IN_TEXT.sub("token=***", format % args)
        sys.stderr.write(f"{self.address_string()} {redact(text)}\n")


class _Server(ThreadingHTTPServer):
    """Koneksi serentak dibatasi semaphore; kelebihan langsung ditutup, tidak antre (M1)."""

    daemon_threads = True
    request_queue_size = 16

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        max_connections: int,
    ) -> None:
        self._slots = threading.BoundedSemaphore(max_connections)
        super().__init__(address, handler)

    def process_request(self, request: object, client_address: object) -> None:
        conn = cast("socket.socket", request)
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(conn)
            return
        try:
            super().process_request(conn, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: object, client_address: object) -> None:
        try:
            super().process_request_thread(cast("socket.socket", request), client_address)
        finally:
            self._slots.release()


class _Server6(_Server):
    address_family = socket.AF_INET6


def make_server(app: DashboardApp, host: str, port: int) -> ThreadingHTTPServer:
    attrs = {"app": app, "bound_host": host, "timeout": app.request_timeout_s}
    handler = type("BoundDashboardHandler", (DashboardHandler,), attrs)
    server_class = _Server6 if ":" in host else _Server
    return server_class((host, port), handler, max_connections=app.max_connections)
