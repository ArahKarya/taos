"""Parsing kepala request proxy (murni, tanpa socket) untuk `proxy.EgressProxy`.

Hanya dua bentuk yang diterima: `CONNECT host:port` (TLS, wss, ws lewat tunnel) dan absolute-form
`GET|HEAD http://host[:port]/path` (HTTP polos, termasuk upgrade WebSocket). Selain itu ditolak.
HTTP polos tanpa badan (Content-Length bukan 0 / Transfer-Encoding ditolak), dan `Host` selalu
diambil dari target, bukan dari klien (review R2 L2).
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
    upgrade: bool = False  # HTTP polos dengan upgrade WebSocket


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
    if _has_body(headers):
        raise _bad("request bodies are not proxied (read-only)")
    # Host dari target: Host klien bisa menunjuk vhost lain di IP yang sudah dicek.
    kept = [f"Host: {parts.netloc}"]
    kept += [h for h in headers if _name(h) not in _HOP_BY_HOP and _name(h) != "host"]
    # Satu request per koneksi: koneksi ke upstream sudah dipin ke satu IP yang dicek.
    kept.append("Connection: Upgrade" if upgrade else "Connection: close")
    head = "\r\n".join([f"{method} {origin} {version}", *kept, "", ""]).encode("latin-1")
    return ProxyRequest(
        method, parts.hostname.lower(), port, tunnel=False, head=head, upgrade=upgrade
    )


def _name(header: str) -> str:
    return header.split(":", 1)[0].strip().lower()


def _has_body(headers: list[str]) -> bool:
    for header in headers:
        name, _sep, value = header.partition(":")
        name = name.strip().lower()
        if name == "transfer-encoding" or (name == "content-length" and value.strip() != "0"):
            return True
    return False


def status_of(head: bytes) -> int:
    """Kode status baris pertama respons upstream; 0 bila tidak terbaca."""
    parts = head.split(b"\r\n", 1)[0].split(b" ", 2)
    return int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0


def _is_upgrade(headers: list[str]) -> bool:
    values = {
        name.strip().lower(): value.strip().lower()
        for name, _sep, value in (h.partition(":") for h in headers)
    }
    return "upgrade" in values.get("connection", "") and values.get("upgrade") == "websocket"


def response(status: int, reason: str) -> bytes:
    return f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
