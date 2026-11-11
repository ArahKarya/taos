"""Server HTTP stdlib webhook masuk (B54): hanya `POST /webhook`, semua metode lain 405.

Urutan pemeriksaan (murah dulu, rahasia terakhir): path -> Host allowlist -> batas laju per
sumber dan global (dihitung untuk SETIAP permintaan, termasuk yang nanti ditolak) -> panjang body
(tidak dibaca bila melebihi batas) -> Content-Type -> timestamp dalam jendela -> HMAC
(waktu-konstan) -> belum pernah dipakai (replay) -> skema JSON ketat -> aksi.

Setiap permintaan dicatat (diterima/ditolak + alasan + alamat sumber), tanpa rahasia, tanpa body,
tanpa catatan pengirim. Jawaban penolakan autentikasi seragam (`unauthorized`).
"""

import contextlib
import hashlib
import http.client
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from taos.config.automation_schema import WebhookConfig
from taos.dashboard.auth import client_key
from taos.dashboard.bounded import bounded_server
from taos.dashboard.guards import MAX_HEADER_BYTES, MAX_REQUEST_LINE, host_allowed
from taos.webhook.dispatch import Outcome
from taos.webhook.protocol import (
    PATH,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    Payload,
    PayloadError,
    RateLimiter,
    ReplayCache,
    content_length,
    parse_payload,
    safe_method,
    signature_ok,
    timestamp_problem,
)

_log = logging.getLogger("taos.webhook")
Dispatch = Callable[[Payload, str], Outcome]
_SECURITY_HEADERS = (("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-store"))


class Rejected(Exception):  # noqa: N818 - alur kendali internal, bukan error program
    def __init__(self, status: HTTPStatus, reason: str, public: str | None = None) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason  # untuk log (tanpa isi body/rahasia)
        self.public = public or reason  # untuk jawaban HTTP


@dataclass(frozen=True)
class WebhookApp:
    secret: str
    settings: WebhookConfig
    dispatch: Dispatch
    per_source: RateLimiter
    overall: RateLimiter
    replay: ReplayCache
    clock: Callable[[], float] = time.time
    request_timeout_s: float = 5  # per baca socket
    request_deadline_s: float = 15  # total per koneksi, termasuk aksi (M1)
    max_connections: int = 8
    max_per_ip: int = 2

    @classmethod
    def build(
        cls,
        secret: str,
        settings: WebhookConfig,
        dispatch: Dispatch,
        *,
        request_timeout_s: float = 5,
    ) -> "WebhookApp":
        return cls(
            secret, settings, dispatch,
            per_source=RateLimiter(limit=settings.per_source_per_minute),
            overall=RateLimiter(limit=settings.global_per_minute),
            replay=ReplayCache(),
            request_timeout_s=request_timeout_s,
        )  # fmt: skip


class WebhookHandler(BaseHTTPRequestHandler):
    server_version = "taos-webhook"
    sys_version = ""
    app: WebhookApp
    bound_host: str
    raw_requestline: bytes

    def do_POST(self) -> None:
        client = self.client_address[0]
        try:
            outcome = self._handle(client)
        except Rejected as exc:
            _log.info("webhook rejected %d from %s: %s", exc.status, client, exc.reason)
            self.close_connection = True
            self._send(exc.status, {"status": "rejected", "detail": exc.public})
            return
        except Exception:
            _log.exception("webhook action failed")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"status": "error", "detail": "failed"})
            return
        verdict = "accepted" if outcome.status == HTTPStatus.ACCEPTED else "not done"
        _log.info("webhook %s %d from %s: %s", verdict, outcome.status, client, outcome.detail)
        self._send(outcome.status, {"status": verdict.replace(" ", "_"), "detail": outcome.detail})

    def __getattr__(self, name: str) -> Callable[[], None]:
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def _not_allowed(self) -> None:
        client = self.client_address[0]
        method = safe_method(self.command or "")  # dari pengirim: disaring sebelum masuk log
        self.close_connection = True
        if not self.app.per_source.allow(client_key(client)):
            _log.info("webhook rejected 429 from %s: per-source rate limit (%s)", client, method)
            self._send(HTTPStatus.TOO_MANY_REQUESTS,
                       {"status": "rejected", "detail": "per-source rate limit"})  # fmt: skip
            return
        _log.info("webhook rejected 405 from %s: method %s", client, method)
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, {"status": "rejected", "detail": "POST only"},
                   ("Allow", "POST"))  # fmt: skip

    def parse_request(self) -> bool:
        if len(self.raw_requestline) > MAX_REQUEST_LINE:
            # Baris tidak diparse: atribut yang dibaca send_error diisi aman, header dibuang agar
            # close() tidak mengirim RST sebelum klien membaca 414 (sama dengan dashboard).
            self.command, self.requestline = None, "(request line too long)"  # pyright: ignore[reportAttributeAccessIssue]
            self.request_version = "HTTP/1.0"
            with contextlib.suppress(OSError, http.client.HTTPException):
                http.client.parse_headers(self.rfile)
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

    def _handle(self, client: str) -> Outcome:
        self._guard(client)
        body = self._body()
        request_id = self._authenticate(body)
        try:
            payload = parse_payload(body)
        except PayloadError as exc:
            raise Rejected(HTTPStatus.BAD_REQUEST, f"schema: {exc}") from None
        return self.app.dispatch(payload, request_id)

    def _guard(self, client: str) -> None:
        # Lalu lintas tanpa autentikasi hanya dibatasi per sumber; batas global dihitung setelah
        # HMAC, jadi sampah dari satu alamat tidak bisa menutup webhook bagi pengirim sah (M1).
        if not self.app.per_source.allow(client_key(client)):
            raise Rejected(HTTPStatus.TOO_MANY_REQUESTS, "per-source rate limit")
        if self.path != PATH:
            raise Rejected(HTTPStatus.NOT_FOUND, "unknown path", "not found")
        allowed = self.app.settings.allowed_hosts
        if not host_allowed(self.headers.get("Host"), self.bound_host, allowed):
            raise Rejected(HTTPStatus.MISDIRECTED_REQUEST, "host not allowed")

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise Rejected(HTTPStatus.LENGTH_REQUIRED, "chunked body", "Content-Length required")
        length = content_length(self.headers.get("Content-Length", ""))
        if length is None:
            raise Rejected(
                HTTPStatus.LENGTH_REQUIRED, "bad content length", "Content-Length required"
            )
        if length > self.app.settings.max_body_bytes:
            raise Rejected(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"body {length} bytes", "too large")
        media = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if media != "application/json":
            raise Rejected(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "content type", "JSON only")
        body = self.rfile.read(length)
        if len(body) != length:
            raise Rejected(HTTPStatus.BAD_REQUEST, "truncated body")
        return body

    def _authenticate(self, body: bytes) -> str:
        """Id permintaan (dari tanda tangan) bila sah; selain itu `Rejected` 401 seragam."""
        app, now = self.app, self.app.clock()
        stamp = self.headers.get(TIMESTAMP_HEADER)
        window = app.settings.replay_window_s
        problem = timestamp_problem(stamp, now=now, window_s=window)
        if problem is not None:
            raise Rejected(HTTPStatus.UNAUTHORIZED, problem, "unauthorized")
        presented = self.headers.get(SIGNATURE_HEADER, "")
        if not signature_ok(app.secret, (stamp or "").strip(), body, presented):
            raise Rejected(HTTPStatus.UNAUTHORIZED, "bad signature", "unauthorized")
        key = presented.strip().lower()
        if not app.overall.allow("*"):  # sebelum replay dicatat: pengirim sah bisa mengulang
            raise Rejected(HTTPStatus.TOO_MANY_REQUESTS, "global rate limit")
        # Kedaluwarsa = akhir jendela timestamp ini; setelah itu timestamp-nya sudah basi.
        if not app.replay.first_use(key, expires_at=int(stamp or 0) + window + 1, now=now):
            raise Rejected(HTTPStatus.UNAUTHORIZED, "replayed request", "unauthorized")
        return hashlib.sha256(key.encode("ascii")).hexdigest()[:16]

    def _send(self, status: HTTPStatus, body: dict[str, str], *extra: tuple[str, str]) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        for name, value in (*_SECURITY_HEADERS, *extra):
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        # Log akses stdlib dimatikan: setiap permintaan sudah dicatat sekali di atas.
        return


def make_webhook_server(app: WebhookApp, host: str, port: int) -> ThreadingHTTPServer:
    attrs = {"app": app, "bound_host": host, "timeout": app.request_timeout_s}
    handler = type("BoundWebhookHandler", (WebhookHandler,), attrs)
    return bounded_server(
        host, port, handler, max_connections=app.max_connections, max_per_ip=app.max_per_ip,
        deadline_s=app.request_deadline_s,
    )  # fmt: skip
