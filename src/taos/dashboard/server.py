"""Server HTTP stdlib dashboard (B46 + U1/B58).

Halaman lama `/` dan `/api/summary.json` tidak berubah. U1 menambah API JSON `/api/v1/*` (GET
hanya-baca; satu-satunya non-GET adalah `POST /api/v1/login|logout` yang hanya mengurus sesi),
stream SSE `/api/v1/stream`, dan SPA statis `/app`. Tidak ada route yang menulis journal: semua
bacaan lewat koneksi `mode=ro`. Token di URL tidak pernah masuk log akses.
"""

import contextlib
import http.client
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from typing import cast
from urllib.parse import parse_qs, urlsplit

from taos.dashboard import actions, api, login, static, strategy_validate
from taos.dashboard.apijson import JSON_TYPE, ApiError
from taos.dashboard.app import DashboardApp
from taos.dashboard.auth import SESSION_COOKIE
from taos.dashboard.bounded import BoundedServer, StreamLimits, bounded_server, client_gone
from taos.dashboard.guards import (
    MAX_HEADER_BYTES,
    MAX_REQUEST_LINE,
    cross_site,
    document_navigation,
    host_allowed,
    tailnet_verdict,
)
from taos.dashboard.httpresp import (
    HSTS,
    PAGE_SECURITY,
    Response,
    api_error,
    clear_cookie,
    session_cookie,
    text,
)
from taos.dashboard.render import render_page, session_expired_page, summary_json
from taos.dashboard.stream import ActivityFeed, StreamSession, busy_body
from taos.obs.logging import redact

__all__ = ["DashboardApp", "DashboardHandler", "make_server"]

PAGE = "/"
LEGACY = "/legacy"  # halaman lama; `/` mengalihkan ke /app/ bila build SPA ada
SUMMARY = "/api/summary.json"
STREAM = "/api/v1/stream"
POST_ROUTES = {"/api/v1/login", "/api/v1/logout"}
ALLOWED = "GET, HEAD"
_TOKEN_IN_TEXT = re.compile(r"token=[^&\s\"]*")
_CHALLENGE = ("WWW-Authenticate", 'Bearer realm="taos"')


@dataclass(frozen=True)
class _Credentials:
    profiles: tuple[str, ...]
    stale_cookie: bool = False
    session: str | None = None  # id sesi cookie yang dipakai (untuk cek ulang di stream)


def _is_api(path: str) -> bool:
    return path.startswith(api.PREFIX)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "taos-dashboard"
    sys_version = ""
    app: DashboardApp  # diisi subclass dari `make_server`
    bound_host: str
    raw_requestline: bytes

    def do_GET(self) -> None:
        self._dispatch_get(head=False)

    def do_HEAD(self) -> None:
        self._dispatch_get(head=True)

    def do_POST(self) -> None:
        self.close_connection = True  # body yang tidak dibaca tidak boleh jadi permintaan berikut
        path = urlsplit(self.path).path
        if actions.is_action_path(path) or strategy_validate.is_validate_path(path):
            self._send(self._handle_action(path), head=False)
            return
        if path not in POST_ROUTES:
            self._not_allowed()
            return
        self._send(self._handle_post(path), head=False)

    def _handle_action(self, path: str) -> Response:
        """U3 (B60): aksi tulis; semua pemeriksaan di `actions`, eksekusi di daemon."""
        refused = self._pre_auth(path)
        if refused is not None:
            return refused
        request = actions.ActionRequest(
            headers=self.headers, peer=self.client_address[0], port=int(self.client_address[1]),
            scheme="https" if self._secure else "http", read_body=self.rfile.read,
            local=self._local_address(),
        )  # fmt: skip
        if strategy_validate.is_validate_path(path):  # U4b: validasi tanpa simpan
            return strategy_validate.handle_validate(self.app, path, request)
        return actions.handle_action(self.app, path, request)

    def __getattr__(self, name: str) -> Callable[[], None]:
        # BaseHTTPRequestHandler mencari `do_<METODE>`: metode lain -> 405.
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def _not_allowed(self) -> None:
        self.close_connection = True
        if _is_api(urlsplit(self.path).path):
            error = ApiError(405, "method_not_allowed", "method not allowed")
            target = urlsplit(self.path).path
            post = actions.is_action_path(target) or strategy_validate.is_validate_path(target)
            allow = "POST" if target in POST_ROUTES or post else ALLOWED
            self._send(api_error(error, ("Allow", allow)), head=False)
            return
        allow = ("Allow", ALLOWED)
        self._send(text(HTTPStatus.METHOD_NOT_ALLOWED, "read-only dashboard\n", allow), head=False)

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
        if self.app.tailnet and self._verdict() != "accept":
            # Peer `reject` sudah ditutup di jalur accept server; yang sampai di sini adalah
            # perangkat tailnet di luar `allowed_peers`: 403 ramah sebelum apa pun.
            self.close_connection = True
            self._send(self._peer_refused(), head=self.command == "HEAD")
            return False
        return True

    def _local_address(self) -> str | None:
        try:
            return str(cast("tuple[str, int]", self.connection.getsockname())[0])
        except OSError:
            return None  # peer tetap dinilai lokal bila loopback; lainnya whois seperti biasa

    def _verdict(self) -> str:
        local = cast("tuple[str, int]", self.connection.getsockname())[0]
        return tailnet_verdict(self.client_address[0], local, self.app.allowed_peers,
                               trust_loopback=self.app.trust_loopback)  # fmt: skip

    def _peer_refused(self) -> Response:
        path = urlsplit(self.path).path
        page = static.forbidden_response(self.app.webapp, path, self.headers.get("Accept"))
        if page is not None:
            return page
        if _is_api(path):
            return api_error(ApiError(403, "forbidden", "this device is not allowed"))
        return text(HTTPStatus.FORBIDDEN, "this device is not allowed\n")

    def _drain_headers(self) -> None:
        # Header yang belum dibaca membuat close() mengirim RST dan klien kehilangan 414-nya.
        with contextlib.suppress(OSError, http.client.HTTPException):
            http.client.parse_headers(self.rfile)

    # --- penjaga bersama --------------------------------------------------------------------

    def _pre_auth(self, path: str) -> Response | None:
        """Host allowlist, Fetch Metadata, dan lockout, sebelum kredensial apa pun dibaca."""
        loopback_names = not self.app.tailnet or self.app.trust_loopback
        host = self.headers.get("Host")
        if not host_allowed(
            host, self.bound_host, self.app.allowed_hosts, loopback_names=loopback_names
        ):
            return text(HTTPStatus.MISDIRECTED_REQUEST, "host not allowed\n")
        if cross_site(self.headers.get("Sec-Fetch-Site")) and not self._shell_navigation(path):
            if _is_api(path):
                return api_error(ApiError(403, "forbidden", "cross-site requests are refused"))
            return text(HTTPStatus.FORBIDDEN, "cross-site requests are refused\n")
        if self.app.auth.blocked(self.client_address[0]):
            retry = ("Retry-After", "300")
            if _is_api(path):
                return api_error(ApiError(429, "rate_limited", "too many failed attempts"), retry)
            return text(HTTPStatus.TOO_MANY_REQUESTS, "too many failed attempts\n", retry)
        return None

    def _shell_navigation(self, path: str) -> bool:
        """Tautan dari aplikasi lain ke cangkang SPA (atau redirect `/` ke sana): tanpa data.

        Hanya GET/HEAD, hanya navigasi dokumen tingkat atas, hanya `/app*` di luar aset dan `/`
        saat build ada (di sana `/` cuma mengalihkan). API, stream, aset, `/legacy`, dan semua
        POST lintas situs tetap ditolak.
        """
        if self.command not in {"GET", "HEAD"} or self.app.webapp.index is None:
            return False
        if not document_navigation(
            self.headers.get("Sec-Fetch-Mode"), self.headers.get("Sec-Fetch-Dest")
        ):
            return False
        shell = static.is_app_path(path) and not path.startswith(static.ASSETS)
        return shell or (path == PAGE and not urlsplit(self.path).query)

    @property
    def _secure(self) -> bool:
        return self.app.tls is not None

    # --- GET/HEAD ---------------------------------------------------------------------------

    def _dispatch_get(self, *, head: bool) -> None:
        url = urlsplit(self.path)
        if actions.is_action_path(url.path):
            self._not_allowed()  # aksi hanya POST
            return
        if static.is_app_path(url.path):
            # SPA tidak memuat data: tanpa autentikasi, tetap di balik Host allowlist.
            blocked = self._pre_auth(url.path)
            self._send(blocked or static.serve(self.app.webapp, url.path), head=head)
            return
        if url.path == STREAM and not head:
            self._stream(url.query)
            return
        self._send(self._handle(), head=head)

    def _handle(self) -> Response:
        url = urlsplit(self.path)
        refused = self._pre_auth(url.path)
        if refused is not None:
            return refused
        if url.path == PAGE and self.app.webapp.index is not None and not url.query:
            # Operator mengetik nama host polos: ke SPA. Halaman lama tetap di /legacy.
            return Response(HTTPStatus.FOUND, headers=(("Location", "/app/"),))
        query = parse_qs(url.query)
        query_token = query.get("token", [None])[0]
        credentials = self._authenticate(self.client_address[0], query_token)
        if not credentials.profiles:
            return self._unauthorized(url.path, stale=credentials.stale_cookie)
        if _is_api(url.path):
            # `?token=` di API mengautentikasi permintaan ini saja, tanpa redirect.
            peer, port = self.client_address[0], int(self.client_address[1])
            reply = api.handle_get(self.app, url.path, query, credentials.profiles, peer=peer,
                                   port=port, local=self._local_address())  # fmt: skip
            return Response(reply.status, reply.body, JSON_TYPE, reply.headers)
        if query_token is not None and not self.app.tailnet:
            # Mode tailnet: `?token=` diabaikan sepenuhnya (tidak ada cookie sesi dibuat).
            return self._login_redirect(url.path, credentials.profiles)
        return self._route(url.path, credentials.profiles)

    def _authenticate(self, client: str, query_token: str | None) -> _Credentials:
        if self.app.tailnet:
            # Peer sudah diperiksa di parse_request; token/cookie tidak dipakai di mode ini.
            return _Credentials(self.app.profiles)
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
        return _Credentials(profiles, stale_cookie=not profiles, session=session)

    def _unauthorized(self, path: str, *, stale: bool) -> Response:
        clear = ("Set-Cookie", clear_cookie(secure=self._secure))
        if _is_api(path):
            extra = (clear,) if stale else ()
            return api_error(ApiError(401, "unauthorized", "unauthorized"), _CHALLENGE, *extra)
        if not stale:
            return text(HTTPStatus.UNAUTHORIZED, "unauthorized\n", _CHALLENGE)
        body = session_expired_page().encode("utf-8")
        return Response(HTTPStatus.UNAUTHORIZED, body, "text/html; charset=utf-8",
                        (_CHALLENGE, clear))  # fmt: skip

    def _cookie(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            morsel = SimpleCookie(raw).get(SESSION_COOKIE)
        except CookieError:
            return None
        return morsel.value if morsel is not None and morsel.value else None

    def _login_redirect(self, path: str, profiles: tuple[str, ...]) -> Response:
        # Token di URL ditukar dengan cookie sesi lalu dialihkan agar token hilang dari URL.
        # Sesi yang masih berlaku digabung: satu browser bisa memantau beberapa profil.
        existing = self._cookie()
        earlier = self.app.auth.check_session(existing) if existing else ()
        merged = tuple(dict.fromkeys((*earlier, *profiles)))
        session = self.app.auth.new_session(merged)
        cookie = session_cookie(session, secure=self._secure)
        target = path if path in {PAGE, LEGACY, SUMMARY} else PAGE
        return Response(
            HTTPStatus.SEE_OTHER, headers=(("Location", target), ("Set-Cookie", cookie))
        )

    def _route(self, path: str, profiles: tuple[str, ...]) -> Response:
        now = self.app.clock()
        if path in {PAGE, LEGACY}:
            html = render_page(self.app.views(profiles, now), now=now, refresh_s=self.app.refresh_s)
            return Response(HTTPStatus.OK, html.encode("utf-8"), "text/html; charset=utf-8")
        if path == SUMMARY:
            body = summary_json(self.app.views(profiles, now), now=now)
            return Response(HTTPStatus.OK, body, "application/json; charset=utf-8")
        return text(HTTPStatus.NOT_FOUND, "not found\n")

    # --- POST login/logout ------------------------------------------------------------------

    def _handle_post(self, path: str) -> Response:
        refused = self._pre_auth(path)
        if refused is not None:
            return refused
        request = login.PostRequest(
            headers=self.headers,
            client=self.client_address[0],
            scheme="https" if self._secure else "http",
            cookie_session=self._cookie(),
            read_body=self.rfile.read,
        )
        if path.endswith("/login"):
            return login.login(self.app, request)
        return login.logout(self.app, request)

    # --- stream SSE -------------------------------------------------------------------------

    def _stream(self, query: str) -> None:
        refused = self._pre_auth(STREAM)
        if refused is not None:
            self._send(refused, head=False)
            return
        token = parse_qs(query).get("token", [None])[0]
        credentials = self._authenticate(self.client_address[0], token)
        if not credentials.profiles:
            self._send(self._unauthorized(STREAM, stale=credentials.stale_cookie), head=False)
            return
        try:
            log_tail = api.stream_log_tail(self.app, parse_qs(query), credentials.profiles)
            activity = api.stream_activity(self.app, parse_qs(query), credentials.profiles)
        except ApiError as exc:
            self._send(api_error(exc), head=False)
            return
        server = cast("BoundedServer", self.server)
        if not server.detach_for_stream():
            busy = Response(503, busy_body(), JSON_TYPE, (("Retry-After", "30"),))
            self._send(busy, head=False)
            return
        self.close_connection = True
        self._stream_headers()
        session = StreamSession(
            app=self.app,
            profiles=self._stream_profiles(credentials),
            write=self._write_flush,
            closing=server.closing,
            gone=lambda: client_gone(self.connection),
            log_tail=log_tail,
            activity=ActivityFeed(activity) if activity is not None else None,
        )
        with contextlib.suppress(OSError, ValueError):  # klien pergi / lambat: stream selesai
            session.run()

    def _stream_profiles(self, credentials: _Credentials) -> Callable[[], tuple[str, ...]]:
        session = credentials.session
        fixed = tuple(api.visible(self.app, credentials.profiles))
        if session is None:
            return lambda: fixed  # Bearer/?token=: token tidak kedaluwarsa
        return lambda: tuple(api.visible(self.app, self.app.auth.check_session(session)))

    def _stream_headers(self) -> None:
        self.send_response(HTTPStatus.OK)
        for name, value in self._security(PAGE_SECURITY):
            self.send_header(name, value)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.wfile.flush()

    def _write_flush(self, data: bytes) -> None:
        self.wfile.write(data)
        self.wfile.flush()

    # --- kirim ------------------------------------------------------------------------------

    def _security(self, base: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        return (*base, HSTS) if self._secure else base

    def _send(self, response: Response, *, head: bool) -> None:
        self.send_response(response.status)
        for name, value in (*self._security(response.security), *response.headers):
            self.send_header(name, value)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        if not head:
            self.wfile.write(response.body)

    def log_message(self, format: str, *args: object) -> None:
        # Baris permintaan memuat query: token dibuang sebelum apa pun ditulis.
        text_ = _TOKEN_IN_TEXT.sub("token=***", format % args)
        sys.stderr.write(f"{self.address_string()} {redact(text_)}\n")


def make_server(app: DashboardApp, host: str, port: int) -> BoundedServer:
    attrs = {"app": app, "bound_host": host, "timeout": app.request_timeout_s}
    handler = type("BoundDashboardHandler", (DashboardHandler,), attrs)
    streams = StreamLimits(
        max_streams=app.stream.max_streams,
        max_streams_per_ip=app.stream.max_streams_per_ip,
        deadline_s=app.stream.hard_deadline_s,
    )
    return bounded_server(
        host, port, handler, max_connections=app.max_connections, max_per_ip=app.max_per_ip,
        deadline_s=app.request_deadline_s, streams=streams, tls=app.tls,
        peer_filter=_peer_filter(app) if app.tailnet else None,
    )  # fmt: skip


def _peer_filter(app: DashboardApp) -> Callable[[str, str], bool]:
    """Dipanggil di jalur accept (sebelum thread/parse): peer `reject` tidak memakan apa pun."""

    def admit(peer: str, local: str) -> bool:
        verdict = tailnet_verdict(peer, local, app.allowed_peers, trust_loopback=app.trust_loopback)
        return verdict != "reject"

    return admit
