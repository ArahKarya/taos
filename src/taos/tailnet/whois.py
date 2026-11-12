"""Identitas peer Tailscale lewat LocalAPI tailscaled (U3, B58 syarat 2, B60).

`GET /localapi/v0/whois?addr=<ip>:<port>` lewat socket unix tailscaled (bawaan
`/var/run/tailscale/tailscaled.sock`; `Host: local-tailscaled.sock`). Jawaban JSON berisi
`Node` (`StableID`, `Name`, `ComputedName`, `Tags`) dan `UserProfile` (`LoginName`,
`DisplayName`). Dari situ hanya diambil login, nama tampilan, nama node, id node, dan tag.

Fail closed: socket hilang, timeout, status bukan 200, JSON rusak, jawaban > 64 KiB, atau login
kosong = `WhoisError` (pemanggil memperlakukannya sebagai "tanpa identitas" = tanpa aksi tulis).
Hasil di-cache per IP peer (30 s; kegagalan 5 s) agar tiap permintaan tidak memukul tailscaled.
"""

import http.client
import json
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

DEFAULT_SOCKET = Path("/var/run/tailscale/tailscaled.sock")
HOST = "local-tailscaled.sock"
TIMEOUT_S = 1.0
MAX_BODY = 64 * 1024
CACHE_TTL_S = 30.0
FAILURE_TTL_S = 5.0
MAX_CACHE = 256
_MAX_TEXT = 256


class WhoisError(RuntimeError):
    """Identitas tidak bisa ditentukan; pesannya aman ditampilkan (tanpa path)."""


@dataclass(frozen=True)
class TailnetIdentity:
    login: str
    display_name: str | None
    node: str | None
    node_id: str | None
    tags: tuple[str, ...]


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float) -> None:
        super().__init__(HOST, timeout=timeout)
        self._unix_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(str(self._unix_path))
        except OSError:
            sock.close()
            raise
        self.sock = sock


def fetch_whois(path: Path, peer: str, port: int, *, timeout_s: float = TIMEOUT_S) -> bytes:
    """Badan jawaban mentah LocalAPI untuk `peer:port`."""
    host = f"[{peer}]" if ":" in peer else peer
    target = "/localapi/v0/whois?addr=" + quote(f"{host}:{port}", safe="")
    conn = _UnixConnection(path, timeout_s)
    try:
        conn.request("GET", target, headers={"Accept": "application/json"})
        response = conn.getresponse()
        body = response.read(MAX_BODY + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise WhoisError(f"tailscaled is not answering ({type(exc).__name__})") from None
    finally:
        conn.close()
    if response.status != 200:
        raise WhoisError(f"tailscaled whois answered HTTP {response.status}")
    if len(body) > MAX_BODY:
        raise WhoisError("tailscaled whois answer is too large")
    return body


def parse_whois(body: bytes) -> TailnetIdentity:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise WhoisError("tailscaled whois answer is not JSON") from None
    root = _obj(data)
    node, user = _obj(root.get("Node")), _obj(root.get("UserProfile"))
    login = _text(user.get("LoginName"))
    if not login:
        raise WhoisError("tailscaled whois answer has no login")
    tags = node.get("Tags")
    tag_list = cast("list[object]", tags) if isinstance(tags, list) else []
    return TailnetIdentity(
        login=login,
        display_name=_text(user.get("DisplayName")),
        node=_node_name(node),
        node_id=_text(node.get("StableID")),
        tags=tuple(t for t in (_text(x) for x in tag_list[:32]) if t),
    )


def _obj(value: object) -> dict[str, Any]:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    if not isinstance(value, str) or not value or len(value) > _MAX_TEXT:
        return None
    return value if value.isprintable() else None


def _node_name(node: dict[str, Any]) -> str | None:
    computed = _text(node.get("ComputedName"))
    if computed:
        return computed
    name = _text(node.get("Name"))
    return name.split(".", 1)[0] if name else None


type Lookup = Callable[[str, int], TailnetIdentity]


@dataclass
class WhoisCache:
    """Cache per IP peer. Satu lookup per IP sekaligus; yang lain menunggu lalu memakai cache."""

    lookup: Lookup
    clock: Callable[[], float] = time.monotonic
    ttl_s: float = CACHE_TTL_S
    failure_ttl_s: float = FAILURE_TTL_S

    def __post_init__(self) -> None:
        self._items: dict[str, tuple[float, TailnetIdentity | str]] = {}
        self._lock = threading.Lock()

    def resolve(self, peer: str, port: int) -> TailnetIdentity:
        with self._lock:
            found = self._fresh(peer)
            if found is None:
                found = self._load(peer, port)
        if isinstance(found, str):
            raise WhoisError(found)
        return found

    def _fresh(self, peer: str) -> TailnetIdentity | str | None:
        item = self._items.get(peer)
        if item is None:
            return None
        ttl = self.failure_ttl_s if isinstance(item[1], str) else self.ttl_s
        return item[1] if self.clock() - item[0] < ttl else None

    def _load(self, peer: str, port: int) -> TailnetIdentity | str:
        try:
            value: TailnetIdentity | str = self.lookup(peer, port)
        except WhoisError as exc:
            value = str(exc)
        if len(self._items) >= MAX_CACHE:
            oldest = min(self._items, key=lambda k: self._items[k][0])
            del self._items[oldest]
        self._items[peer] = (self.clock(), value)
        return value


def socket_lookup(path: Path, *, timeout_s: float = TIMEOUT_S) -> Lookup:
    def lookup(peer: str, port: int) -> TailnetIdentity:
        return parse_whois(fetch_whois(path, peer, port, timeout_s=timeout_s))

    return lookup
