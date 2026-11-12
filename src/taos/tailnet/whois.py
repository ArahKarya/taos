"""Identitas peer Tailscale lewat LocalAPI tailscaled (U3, B58 syarat 2, B60).

`GET /localapi/v0/whois?addr=<ip>:<port>` lewat socket unix tailscaled (bawaan
`/var/run/tailscale/tailscaled.sock`; `Host: local-tailscaled.sock`). Jawaban JSON berisi
`Node` (`StableID`, `Name`, `ComputedName`, `Tags`) dan `UserProfile` (`LoginName`,
`DisplayName`). Dari situ hanya diambil login, nama tampilan, nama node, id node, dan tag.

Fail closed: socket hilang, timeout, status bukan 200, JSON rusak, jawaban > 64 KiB, atau login
kosong = `WhoisError` (pemanggil memperlakukannya sebagai "tanpa identitas" = tanpa aksi tulis).
Hasil di-cache per IP peer (bacaan 30 s; keputusan TULIS paling tua 10 s; kegagalan 5 s) agar
tiap permintaan tidak memukul tailscaled. Lookup tidak memegang kunci global: permintaan untuk IP
yang sama menunggu lookup yang sedang berjalan (dedupe per kunci), IP lain tidak ikut tertahan.

Sebelum socket dipercaya: path harus socket (bukan symlink) milik root (uid 0); selain itu
`WhoisError` (= `identity_unavailable`). User non-root boleh query whois (diverifikasi di Pi).
"""

import http.client
import json
import os
import socket
import stat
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
WRITE_TTL_S = 10.0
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


def check_socket_owner(path: Path, *, owner_uid: int = 0) -> None:
    """Socket LocalAPI hanya dipercaya bila berupa socket asli (bukan symlink) milik `owner_uid`."""
    try:
        info = os.lstat(path)
    except OSError:
        raise WhoisError("tailscaled is not answering (no socket)") from None
    if stat.S_ISLNK(info.st_mode):
        raise WhoisError("tailscaled socket is a symlink; refusing to trust it")
    if not stat.S_ISSOCK(info.st_mode):
        raise WhoisError("tailscaled socket is not a socket")
    if info.st_uid != owner_uid:
        raise WhoisError("tailscaled socket is not owned by root; refusing to trust it")


def fetch_whois(path: Path, peer: str, port: int, *, timeout_s: float = TIMEOUT_S) -> bytes:
    """Badan jawaban mentah LocalAPI `peer:port` (tanpa cek pemilik; lihat `socket_lookup`)."""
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
    """Cache per IP peer. Kunci global hanya untuk kamus; lookup berjalan di luar kunci, satu per IP
    sekaligus (yang lain untuk IP itu menunggu hasilnya). `write=True` = umur maksimum 10 s."""

    lookup: Lookup
    clock: Callable[[], float] = time.monotonic
    ttl_s: float = CACHE_TTL_S
    failure_ttl_s: float = FAILURE_TTL_S
    write_ttl_s: float = WRITE_TTL_S

    def __post_init__(self) -> None:
        self._items: dict[str, tuple[float, TailnetIdentity | str]] = {}
        self._inflight: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def resolve(self, peer: str, port: int, *, write: bool = False) -> TailnetIdentity:
        found = self._get(peer, port, write=write)
        if isinstance(found, str):
            raise WhoisError(found)
        return found

    def _get(self, peer: str, port: int, *, write: bool) -> TailnetIdentity | str:
        while True:
            with self._lock:
                found = self._fresh(peer, write=write)
                if found is not None:
                    return found
                waiting = self._inflight.get(peer)
                if waiting is None:
                    done = threading.Event()
                    self._inflight[peer] = done
                    break
            waiting.wait(TIMEOUT_S * 2)  # lookup lain untuk IP ini; lalu baca cache lagi
        try:
            value = self._lookup(peer, port)
            with self._lock:
                self._store(peer, value)
            return value
        finally:
            with self._lock:
                del self._inflight[peer]
            done.set()

    def _fresh(self, peer: str, *, write: bool) -> TailnetIdentity | str | None:
        item = self._items.get(peer)
        if item is None:
            return None
        if isinstance(item[1], str):
            ttl = self.failure_ttl_s
        else:
            ttl = min(self.ttl_s, self.write_ttl_s) if write else self.ttl_s
        return item[1] if self.clock() - item[0] < ttl else None

    def _lookup(self, peer: str, port: int) -> TailnetIdentity | str:
        try:
            return self.lookup(peer, port)
        except WhoisError as exc:
            return str(exc)

    def _store(self, peer: str, value: TailnetIdentity | str) -> None:
        if peer not in self._items and len(self._items) >= MAX_CACHE:
            oldest = min(self._items, key=lambda k: self._items[k][0])
            del self._items[oldest]
        self._items[peer] = (self.clock(), value)


def socket_lookup(path: Path, *, timeout_s: float = TIMEOUT_S, owner_uid: int = 0) -> Lookup:
    """`owner_uid` hanya untuk test (LocalAPI palsu milik user test); produksi selalu 0 (root)."""

    def lookup(peer: str, port: int) -> TailnetIdentity:
        check_socket_owner(path, owner_uid=owner_uid)
        return parse_whois(fetch_whois(path, peer, port, timeout_s=timeout_s))

    return lookup
