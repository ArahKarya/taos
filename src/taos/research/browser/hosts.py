"""Allowlist host dokumen dan penjaga alamat (B65 §0.2).

- Dokumen utama hanya dari host di `research.browser.hosts` (persis atau `*.domain`).
- Setiap request (dokumen maupun sub-sumber) ditolak bila host-nya literal IP non-global atau
  nama yang resolve ke alamat privat/loopback/link-local/CGNAT 100.64/10/metadata. Semua alamat
  hasil resolve harus global: satu alamat privat cukup untuk menolak.
- Hanya port standar http/https: port lain bisa menjangkau layanan host sendiri lewat IP publik.

Izin titik akhir (alamat, port) persis hanya ada sebagai argumen konstruktor (test integrasi dengan
server lokal, rehearsal); config tidak bisa mengisinya.
"""

import ipaddress
import re
import socket
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from taos.config.browser_schema import host_entry
from taos.research.errors import ResearchError
from taos.research.urls import Resolver, is_local_name, is_public_address, literal_address

_STANDARD_PORTS = {"http": 80, "https": 443}
_FORBIDDEN_CHARS = re.compile(r"[\x00-\x20\x7f\\]")
_INLINE_SCHEMES = frozenset({"data", "blob"})


def _system_resolver(host: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None)]


@dataclass(frozen=True)
class HostAllowlist:
    exact: frozenset[str]
    suffixes: frozenset[str]  # `*.binance.com` disimpan sebagai `binance.com`

    @property
    def empty(self) -> bool:
        return not self.exact and not self.suffixes

    def allows(self, host: str) -> bool:
        name = host.strip().lower().rstrip(".")
        if name in self.exact:
            return True
        return any(name.endswith("." + suffix) for suffix in self.suffixes)


def parse_allowlist(entries: Iterable[str]) -> HostAllowlist:
    exact: set[str] = set()
    suffixes: set[str] = set()
    for raw in entries:
        entry = host_entry(raw)
        if entry.startswith("*."):
            suffixes.add(entry[2:])
        else:
            exact.add(entry)
    return HostAllowlist(frozenset(exact), frozenset(suffixes))


def _blocked(host: str, why: str) -> ResearchError:
    return ResearchError("invalid_input", f"blocked address: {host} {why}")


STANDARD_PORTS = frozenset({80, 443})
Endpoint = tuple[str, int]
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


@dataclass
class AddressGuard:
    """Penjaga alamat setelah resolusi DNS.

    Nama di-resolve SEKALI per sesi; alamat yang lolos di-cache dan dipakai proxy untuk koneksi
    (tidak ada resolusi kedua, jadi DNS rebinding tidak bisa mengganti tujuan). Port selain 80/443
    ditolak. `allowed_endpoints` hanya untuk test: pasangan (alamat, port) persis yang boleh
    walaupun bukan publik; config tidak bisa mengisinya.
    """

    resolver: Resolver = _system_resolver
    allowed_endpoints: frozenset[Endpoint] = frozenset()
    _cache: dict[str, ResearchError | tuple[str, ...]] = field(
        default_factory=dict[str, "ResearchError | tuple[str, ...]"]
    )
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def vet(self, host: str, port: int | None = None) -> str:
        """Alamat yang sudah diperiksa untuk (host, port), atau ResearchError."""
        name = host.strip().lower().rstrip(".").strip("[]")
        addresses = self._addresses(name)
        for text in addresses:
            if is_public_address(ipaddress.ip_address(text)):
                continue
            if port is None or (text, port) not in self.allowed_endpoints:
                raise _blocked(name, "is not a public address")
        nonstandard = port is not None and port not in STANDARD_PORTS
        if nonstandard and (addresses[0], port) not in self.allowed_endpoints:
            raise ResearchError("invalid_input", f"blocked port: {port} (only 80/443)")
        return addresses[0]

    def check(self, host: str, port: int | None = None) -> None:
        self.vet(host, port)

    def _addresses(self, name: str) -> tuple[str, ...]:
        with self._lock:  # satu resolusi per host, juga saat proxy dan CDP bertanya bersamaan
            if name not in self._cache:
                self._cache[name] = self._resolve(name)
            cached = self._cache[name]
        if isinstance(cached, ResearchError):
            raise cached
        return cached

    def _resolve(self, name: str) -> ResearchError | tuple[str, ...]:
        if not name or "%" in name:
            return _blocked(name or "?", "is empty or has a zone id")
        try:
            literal = literal_address(name)
        except ResearchError:
            return _blocked(name, "is a malformed IP address")
        if literal is not None:
            return (str(literal),)
        if is_local_name(name):
            return _blocked(name, "is a local or internal name")
        return self._lookup(name)

    def _lookup(self, name: str) -> ResearchError | tuple[str, ...]:
        try:
            found = [a.split("%", 1)[0] for a in self.resolver(name)]
            addresses = tuple(dict.fromkeys(str(ipaddress.ip_address(a)) for a in found))
        except (OSError, ValueError):
            return ResearchError("upstream_error", f"cannot resolve {name}")
        if not addresses:
            return ResearchError("upstream_error", f"cannot resolve {name}")
        return addresses


@dataclass(frozen=True)
class UrlPolicy:
    allowlist: HostAllowlist
    guard: AddressGuard

    def check_document(self, url: str) -> str:
        """URL dokumen utama yang boleh dibuka (dinormalkan), atau ResearchError."""
        normalized, host, port = _parse(url)
        if not self.allowlist.allows(host):
            raise ResearchError(
                "invalid_input",
                f"blocked host: {host} is not in research.browser.hosts; the operator must add it",
            )
        self.guard.check(host, port)
        return normalized

    def check_subresource(self, url: str) -> None:
        """Sub-sumber boleh dari host publik mana pun; `data:`/`blob:` tidak menyentuh jaringan."""
        scheme = url.split(":", 1)[0].lower() if ":" in url else ""
        if scheme in _INLINE_SCHEMES:
            return
        _normalized, host, port = _parse(url)
        self.guard.check(host, port)


def _parse(url: str) -> tuple[str, str, int]:
    raw = url.strip()
    if not raw or _FORBIDDEN_CHARS.search(raw):
        raise ResearchError("invalid_input", "URL rejected: empty or has control characters")
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in _STANDARD_PORTS:
        raise ResearchError("invalid_input", f"URL rejected: scheme {scheme or '?'} refused")
    if "@" in parts.netloc:
        raise ResearchError("invalid_input", "URL rejected: credentials in URLs")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise ResearchError("invalid_input", "URL rejected: missing host")
    try:
        port = parts.port
    except ValueError:
        raise ResearchError("invalid_input", "URL rejected: malformed port") from None
    shown = f"[{host}]" if ":" in host else host
    netloc = shown if port is None or port == _STANDARD_PORTS[scheme] else f"{shown}:{port}"
    effective = port if port is not None else _STANDARD_PORTS[scheme]
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, "")), host, effective
