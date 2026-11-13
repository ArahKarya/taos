"""Parsing kepala request proxy (murni, tanpa socket) untuk `proxy.EgressProxy`.

Hanya dua bentuk yang diterima: `CONNECT host:port` (TLS, wss, ws lewat tunnel) dan absolute-form
`GET|HEAD http://host[:port]/path` (HTTP polos, termasuk upgrade WebSocket). Selain itu ditolak.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from taos.research.browser.netguard import READ_METHODS
from taos.research.errors import ResearchError

MAX_HEAD_BYTES = 32 * 1024
_HOP_BY_HOP = frozenset(
    {"proxy-connection", "proxy-authorization", "proxy-authenticate", "connection", "keep-alive",
     "te", "trailer"}
)  # fmt: skip


@dataclass(frozen=True)
class ProxyRequest:
    method: str
    host: str
    port: int
    tunnel: bool  # True = CONNECT
    head: bytes = b""  # kepala yang diteruskan ke upstream (HTTP polos saja)


def _bad(message: str) -> ResearchError:
    return ResearchError("invalid_input", message)


def parse_head(raw: bytes) -> ProxyRequest:
    try:
        text = raw.decode("latin-1")
    except UnicodeDecodeError:
        raise _bad("unreadable request") from None
    lines = text.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise _bad("malformed request line")
    method, target, version = parts
    headers = [line for line in lines[1:] if line]
    if method.upper() == "CONNECT":
        host, port = _authority(target)
        return ProxyRequest("CONNECT", host, port, tunnel=True)
    if method.upper() not in READ_METHODS:
        raise ResearchError("invalid_input", f"blocked method: {method} (read-only)")
    return _plain(method.upper(), target, version, headers)


def _authority(target: str) -> tuple[str, int]:
    host, sep, port_text = target.rpartition(":")
    if not sep or not port_text.isdigit() or not host:
        raise _bad("CONNECT target must be host:port")
    return host.strip("[]").lower(), int(port_text)


def _plain(method: str, target: str, version: str, headers: list[str]) -> ProxyRequest:
    parts = urlsplit(target)
    if parts.scheme.lower() != "http" or not parts.hostname or "@" in parts.netloc:
        raise _bad("only absolute http:// targets are proxied (https uses CONNECT)")
    try:
        port = parts.port or 80
    except ValueError:
        raise _bad("malformed port") from None
    path = parts.path or "/"
    origin = f"{path}?{parts.query}" if parts.query else path
    upgrade = _is_upgrade(headers)
    kept = [h for h in headers if h.split(":", 1)[0].strip().lower() not in _HOP_BY_HOP]
    if not any(h.lower().startswith("host:") for h in kept):
        kept.insert(0, f"Host: {parts.netloc}")
    # Satu request per koneksi: koneksi ke upstream sudah dipin ke satu IP yang dicek.
    kept.append("Connection: Upgrade" if upgrade else "Connection: close")
    head = "\r\n".join([f"{method} {origin} {version}", *kept, "", ""]).encode("latin-1")
    return ProxyRequest(method, parts.hostname.lower(), port, tunnel=False, head=head)


def _is_upgrade(headers: list[str]) -> bool:
    values = {
        name.strip().lower(): value.strip().lower()
        for name, _sep, value in (h.partition(":") for h in headers)
    }
    return "upgrade" in values.get("connection", "") and values.get("upgrade") == "websocket"


def response(status: int, reason: str) -> bytes:
    return f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
