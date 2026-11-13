"""Allowlist host dokumen dan penjaga alamat (B65 §0.2).

- Dokumen utama hanya dari host di `research.browser.hosts` (persis atau `*.domain`).
- Setiap request (dokumen maupun sub-sumber) ditolak bila host-nya literal IP non-global, alamat
  mesin ini, atau nama lokal. Nama dokumen utama juga di-resolve (bertenggat); nama sub-sumber
  di-resolve proxy egress saat koneksi dibuka, bukan di loop CDP. Semua alamat hasil resolve
  harus global: satu alamat privat cukup untuk menolak.
- Hanya port standar http/https: port lain bisa menjangkau layanan host sendiri lewat IP publik.

Izin titik akhir (alamat, port) persis hanya ada sebagai argumen konstruktor (test integrasi dengan
server lokal, rehearsal); config tidak bisa mengisinya.
"""

import ipaddress
import re
import socket
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from taos.config.browser_schema import host_entry
from taos.research.browser.localaddrs import interface_addresses
from taos.research.browser.resolve import MAX_HOSTS, RESOLVE_TIMEOUT_S, BoundedResolver, blocked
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


STANDARD_PORTS = frozenset({80, 443})
Endpoint = tuple[str, int]


@dataclass
class AddressGuard:
    """Penjaga alamat setelah resolusi DNS.

    Nama di-resolve SEKALI per sesi; alamat yang lolos di-cache dan dipakai proxy untuk koneksi
    (tidak ada resolusi kedua, jadi DNS rebinding tidak bisa mengganti tujuan). Resolusi berjalan
    di thread pekerja dengan tenggat dan tanpa kunci global (`resolve.BoundedResolver`); jumlah
    nama unik per sesi dibatasi. Port selain 80/443 ditolak, begitu juga alamat antarmuka mesin
    ini (`localaddrs`). `allowed_endpoints` hanya untuk test: pasangan (alamat, port) persis yang
    boleh walaupun bukan publik; config tidak bisa mengisinya.
    """

    resolver: Resolver = _system_resolver
    allowed_endpoints: frozenset[Endpoint] = frozenset()
    resolve_timeout_s: float = RESOLVE_TIMEOUT_S
    max_hosts: int = MAX_HOSTS
    own_addresses: frozenset[str] | None = None  # None = baca dari antarmuka mesin ini
    _dns: BoundedResolver = field(init=False, repr=False)
    _own: frozenset[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._dns = BoundedResolver(
            self.resolver, timeout_s=self.resolve_timeout_s, max_hosts=self.max_hosts
        )
        own = interface_addresses() if self.own_addresses is None else self.own_addresses
        self._own = frozenset(str(ipaddress.ip_address(a)) for a in own)

    def vet(self, host: str, port: int | None = None) -> str:
        """Alamat yang sudah diperiksa untuk (host, port), atau ResearchError. Bisa me-resolve."""
        name = _name(host)
        addresses = self._literal_or_none(name)
        if addresses is None:
            outcome = self._dns.lookup(name)
            if isinstance(outcome, ResearchError):
                raise outcome
            addresses = outcome
        self._check_addresses(name, addresses, port)
        return addresses[0]

    def check(self, host: str, port: int | None = None) -> None:
        self.vet(host, port)

    def check_without_dns(self, host: str, port: int | None = None) -> None:
        """Pemeriksaan murah untuk lapisan CDP: literal IP dan nama lokal saja, tanpa resolusi.

        Nama publik diperiksa proxy egress saat koneksi dibuka (setiap koneksi lewat sana).
        """
        name = _name(host)
        addresses = self._literal_or_none(name)
        if addresses is not None:
            self._check_addresses(name, addresses, port)
            return
        test_ports = {p for _a, p in self.allowed_endpoints}
        if port is not None and port not in STANDARD_PORTS and port not in test_ports:
            raise ResearchError("invalid_input", f"blocked port: {port} (only 80/443)")

    def cached_hosts(self) -> int:
        return self._dns.size

    def _literal_or_none(self, name: str) -> tuple[str, ...] | None:
        if not name or "%" in name:
            raise blocked(name or "?", "is empty or has a zone id")
        try:
            literal = literal_address(name)
        except ResearchError:
            raise blocked(name, "is a malformed IP address") from None
        if literal is not None:
            return (str(literal),)
        if is_local_name(name):
            raise blocked(name, "is a local or internal name")
        return None

    def _check_addresses(self, name: str, addresses: tuple[str, ...], port: int | None) -> None:
        for text in addresses:
            allowed = port is not None and (text, port) in self.allowed_endpoints
            if allowed:
                continue
            if text in self._own:
                raise blocked(name, "is an address of this machine")
            if not is_public_address(ipaddress.ip_address(text)):
                raise blocked(name, "is not a public address")
        nonstandard = port is not None and port not in STANDARD_PORTS
        if nonstandard and (addresses[0], port) not in self.allowed_endpoints:
            raise ResearchError("invalid_input", f"blocked port: {port} (only 80/443)")


def _name(host: str) -> str:
    return host.strip().lower().rstrip(".").strip("[]")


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
        """Sub-sumber boleh dari host publik mana pun; `data:`/`blob:` tidak menyentuh jaringan.

        Tanpa DNS (review R2 M1): ini berjalan di loop event CDP, dan getaddrinfo yang lambat
        akan menahan seluruh sesi. Nama diperiksa proxy egress, yang dilewati semua koneksi.
        """
        scheme = url.split(":", 1)[0].lower() if ":" in url else ""
        if scheme in _INLINE_SCHEMES:
            return
        _normalized, host, port = _parse(url)
        self.guard.check_without_dns(host, port)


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
