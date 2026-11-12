"""LocalAPI tailscaled palsu di socket unix (U3): menjawab `GET /localapi/v0/whois?addr=...`.

Bentuk jawaban mengikuti `apitype.WhoIsResponse` tailscaled (Node + UserProfile + CapMap).
"""

import json
import shutil
import socketserver
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, unquote, urlsplit


def not_local(_peer: str, _local: str | None) -> bool:
    """Seam `local_peer` untuk test HTTP: klien test selalu 127.0.0.1, bukan peer tailnet."""
    return False


def whois_body(  # noqa: PLR0913 - satu argumen per kolom jawaban
    login: str = "alice@example.com",
    *,
    display: str = "Alice",
    node: str = "alice-phone",
    node_id: str = "nX1yZ2CNTRL",
    tags: tuple[str, ...] = (),
    address: str = "100.101.102.103",
) -> dict[str, object]:
    return {
        "Node": {
            "ID": 1234567, "StableID": node_id, "Name": f"{node}.tail1234.ts.net.",
            "ComputedName": node, "Addresses": [f"{address}/32"], "Tags": list(tags),
        },
        "UserProfile": {
            "ID": 42, "LoginName": "tagged-devices" if tags else login,
            "DisplayName": "tagged-devices" if tags else display, "ProfilePicURL": "",
        },
        "CapMap": {},
    }  # fmt: skip


@dataclass
class FakeLocalApi:
    path: Path
    # IP peer -> (status, body). IP tanpa entri = 404 seperti tailscaled ("no match for IP").
    answers: dict[str, tuple[int, object]] = field(default_factory=dict[str, tuple[int, object]])
    requests: list[dict[str, str]] = field(default_factory=list[dict[str, str]])

    def set(self, ip: str, body: object, status: int = 200) -> None:
        self.answers[ip] = (status, body)


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    api: FakeLocalApi


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        api = cast("_Server", self.server).api
        url = urlsplit(self.path)
        addr = unquote(parse_qs(url.query).get("addr", [""])[0])
        api.requests.append({"path": url.path, "addr": addr, "host": self.headers.get("Host", "")})
        ip = addr.rsplit(":", 1)[0].strip("[]")
        status, body = api.answers.get(ip, (404, "no match for IP:port"))
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:
        pass

    def address_string(self) -> str:
        return "unix"


@contextmanager
def fake_localapi() -> Iterator[FakeLocalApi]:
    folder = Path(tempfile.mkdtemp(prefix="ts", dir="/tmp"))
    api = FakeLocalApi(folder / "tailscaled.sock")
    server = _Server(str(api.path), _Handler)
    server.api = api
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield api
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(folder, ignore_errors=True)
