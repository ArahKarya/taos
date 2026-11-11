"""Server HTTP stdlib dashboard (B46): hanya GET/HEAD, setiap metode lain 405.

Tidak ada route yang menulis: handler hanya membaca journal lewat koneksi `mode=ro`
(`taos.dashboard.readonly`). Token di URL tidak pernah masuk log akses.
"""

import re
import socket
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from taos.dashboard.auth import SESSION_COOKIE, Authenticator, load_tokens
from taos.dashboard.collect import CollectOptions, collect_profile
from taos.dashboard.readonly import DEFAULT_TIMEOUT_S
from taos.dashboard.render import render_page, summary_json
from taos.dashboard.views import ProfileView
from taos.obs.logging import redact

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


@dataclass(frozen=True)
class DashboardApp:
    profiles: tuple[str, ...]
    auth: Authenticator
    collect: CollectOptions
    refresh_s: int = 15

    @classmethod
    def create(
        cls,
        profiles: Sequence[str],
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_failures: int = 10,
        refresh_s: int = 15,
    ) -> "DashboardApp":
        """Memuat token dari `.env` tiap profil; profil tanpa token membuat start ditolak."""
        tokens = load_tokens(profiles)
        return cls(
            profiles=tuple(profiles),
            auth=Authenticator(tokens, max_failures=max_failures),
            collect=CollectOptions(timeout_s=timeout_s),
            refresh_s=refresh_s,
        )

    def views(self, allowed: Sequence[str], now: datetime) -> list[ProfileView]:
        return [collect_profile(p, self.collect, now) for p in self.profiles if p in allowed]


@dataclass(frozen=True)
class _Response:
    status: HTTPStatus
    body: bytes = b""
    content_type: str = "text/plain; charset=utf-8"
    headers: tuple[tuple[str, str], ...] = ()


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "taos-dashboard"
    sys_version = ""
    app: DashboardApp  # diisi subclass dari `make_server`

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
        response = _Response(HTTPStatus.METHOD_NOT_ALLOWED, b"read-only dashboard\n",
                             headers=(("Allow", ALLOWED),))  # fmt: skip
        self._send(response, head=False)

    def _handle(self) -> _Response:
        client = self.client_address[0]
        if self.app.auth.blocked(client):
            return _Response(HTTPStatus.TOO_MANY_REQUESTS, b"too many failed attempts\n",
                             headers=(("Retry-After", "300"),))  # fmt: skip
        url = urlsplit(self.path)
        query_token = parse_qs(url.query).get("token", [None])[0]
        profiles = self._authenticate(client, query_token)
        if not profiles:
            return _Response(HTTPStatus.UNAUTHORIZED, b"unauthorized\n",
                             headers=(("WWW-Authenticate", 'Bearer realm="taos"'),))  # fmt: skip
        if query_token is not None:
            return self._login_redirect(url.path, profiles)
        return self._route(url.path, profiles)

    def _authenticate(self, client: str, query_token: str | None) -> tuple[str, ...]:
        header = self.headers.get("Authorization", "")
        if header:
            scheme, _, token = header.partition(" ")
            if scheme.lower() != "bearer":
                self.app.auth.record_failure(client)
                return ()
            return self.app.auth.check_token(token.strip(), client).profiles
        if query_token is not None:
            return self.app.auth.check_token(query_token, client).profiles
        session = self._cookie()
        if session is None:
            return ()
        profiles = self.app.auth.check_session(session)
        if not profiles:
            self.app.auth.record_failure(client)
        return profiles

    def _cookie(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            morsel = SimpleCookie(raw).get(SESSION_COOKIE)
        except CookieError:
            return None
        return morsel.value if morsel is not None else None

    def _login_redirect(self, path: str, profiles: tuple[str, ...]) -> _Response:
        # Token di URL ditukar dengan cookie sesi, lalu dialihkan agar token hilang dari URL.
        session = self.app.auth.new_session(profiles)
        cookie = f"{SESSION_COOKIE}={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200"
        target = path if path in {PAGE, SUMMARY} else PAGE
        headers = (("Location", target), ("Set-Cookie", cookie))
        return _Response(HTTPStatus.SEE_OTHER, headers=headers)

    def _route(self, path: str, profiles: tuple[str, ...]) -> _Response:
        now = datetime.now(UTC)
        if path == PAGE:
            html = render_page(self.app.views(profiles, now), now=now, refresh_s=self.app.refresh_s)
            return _Response(HTTPStatus.OK, html.encode("utf-8"), "text/html; charset=utf-8")
        if path == SUMMARY:
            body = summary_json(self.app.views(profiles, now), now=now)
            return _Response(HTTPStatus.OK, body, "application/json; charset=utf-8")
        return _Response(HTTPStatus.NOT_FOUND, b"not found\n")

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
    daemon_threads = True


class _Server6(_Server):
    address_family = socket.AF_INET6


def make_server(app: DashboardApp, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundDashboardHandler", (DashboardHandler,), {"app": app})
    server_class = _Server6 if ":" in host else _Server
    return server_class((host, port), handler)
