"""Allowlist host dokumen dan penjaga alamat (B65 §0.2).

- Dokumen utama hanya dari host di `research.browser.hosts` (persis atau `*.domain`).
- Setiap request (dokumen maupun sub-sumber) ditolak bila host-nya literal IP non-global atau
  nama yang resolve ke alamat privat/loopback/link-local/CGNAT 100.64/10/metadata. Semua alamat
  hasil resolve harus global: satu alamat privat cukup untuk menolak.
- Hanya port standar http/https: port lain bisa menjangkau layanan host sendiri lewat IP publik.

Izin loopback hanya ada sebagai argumen konstruktor (test integrasi dengan server lokal); config
tidak bisa menyalakannya.
"""

import ipaddress
import re
import socket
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


@dataclass
class AddressGuard:
    """Penjaga alamat setelah resolusi DNS; hasil per host di-cache selama satu sesi."""

    resolver: Resolver = _system_resolver
    allow_loopback: bool = False
    _cache: dict[str, ResearchError | None] = field(
        default_factory=dict[str, "ResearchError | None"]
    )

    def check(self, host: str) -> None:
        name = host.strip().lower().rstrip(".").strip("[]")
        if name not in self._cache:
            self._cache[name] = self._verdict(name)
        failure = self._cache[name]
        if failure is not None:
            raise failure

    def is_loopback_literal(self, host: str) -> bool:
        try:
            address = literal_address(host.strip("[]"))
        except ResearchError:
            return False
        return self.allow_loopback and address is not None and address.is_loopback

    def _verdict(self, name: str) -> ResearchError | None:
        if not name or "%" in name:
            return _blocked(name or "?", "is empty or has a zone id")
        try:
            literal = literal_address(name)
        except ResearchError:
            return _blocked(name, "is a malformed IP address")
        if literal is not None:
            return None if self._allowed(literal) else _blocked(name, "is not a public address")
        if is_local_name(name):
            return _blocked(name, "is a local or internal name")
        return self._resolved(name)

    def _resolved(self, name: str) -> ResearchError | None:
        try:
            addresses = [a.split("%", 1)[0] for a in self.resolver(name)]
        except OSError:
            return ResearchError("upstream_error", f"cannot resolve {name}")
        if not addresses:
            return ResearchError("upstream_error", f"cannot resolve {name}")
        for text in addresses:
            if not self._allowed(ipaddress.ip_address(text)):
                return _blocked(name, "resolves to a non-public address")
        return None

    def _allowed(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        if is_public_address(address):
            return True
        return self.allow_loopback and address.is_loopback


@dataclass(frozen=True)
class UrlPolicy:
    allowlist: HostAllowlist
    guard: AddressGuard

    def check_document(self, url: str) -> str:
        """URL dokumen utama yang boleh dibuka (dinormalkan), atau ResearchError."""
        normalized, host = self._parse(url)
        if not self.allowlist.allows(host):
            raise ResearchError(
                "invalid_input",
                f"blocked host: {host} is not in research.browser.hosts; the operator must add it",
            )
        self.guard.check(host)
        return normalized

    def check_subresource(self, url: str) -> None:
        """Sub-sumber boleh dari host publik mana pun; `data:`/`blob:` tidak menyentuh jaringan."""
        scheme = url.split(":", 1)[0].lower() if ":" in url else ""
        if scheme in _INLINE_SCHEMES:
            return
        _normalized, host = self._parse(url)
        self.guard.check(host)

    def _parse(self, url: str) -> tuple[str, str]:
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
        netloc = self._netloc(parts.netloc, host, scheme)
        path = parts.path or "/"
        return urlunsplit((scheme, netloc, path, parts.query, "")), host

    def _netloc(self, netloc: str, host: str, scheme: str) -> str:
        try:
            port = urlsplit(f"//{netloc}").port
        except ValueError:
            raise ResearchError("invalid_input", "URL rejected: malformed port") from None
        shown = f"[{host}]" if ":" in host else host
        if port is None or port == _STANDARD_PORTS[scheme]:
            return shown
        if self.guard.is_loopback_literal(host):  # hanya dengan izin test
            return f"{shown}:{port}"
        raise ResearchError("invalid_input", "URL rejected: only standard http/https ports")
