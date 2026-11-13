"""Keamanan URL (docs/06 R10, R17): normalisasi URL publik, pencocokan host, pembersih rahasia.

Pertahanan SSRF untuk tool yang menerima URL dari model: hanya http(s), tanpa userinfo, tanpa host
lokal/internal/metadata cloud, tanpa literal IP non-global (termasuk ejaan IPv4 lawas), dan nama
host yang di-resolve juga harus global. Redirect diperiksa ulang oleh fetcher.
"""

import ipaddress
import re
import socket
from collections.abc import Callable, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from taos.research.errors import ResearchError

_BLOCKED_SUFFIXES = (".local", ".internal", ".lan", ".localhost", ".home", ".corp", ".intranet")
_BLOCKED_HOSTS = frozenset(
    {"localhost", "metadata", "metadata.google.internal", "instance-data", "metadata.azure.com"}
)
_FORBIDDEN_CHARS = re.compile(r"[\x00-\x20\x7f\\]")
_LEGACY_IPV4 = re.compile(r"^(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]+|[0-9]+)){0,3}$", re.IGNORECASE)
_SECRET_KEYS = re.compile(r"(token|key|secret|signature|sig|password|passwd|auth|session)", re.I)
_USERINFO = re.compile(r"(https?://)[^/@\s]+@", re.IGNORECASE)
_SECRET_PARAM = re.compile(
    r"([?&#](?:[a-z_]*(?:token|key|secret|signature|sig|password|auth)[a-z_]*)=)[^&#\s]+", re.I
)

Resolver = Callable[[str], Iterable[str]]


def _system_resolver(host: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None)]


def _bad(message: str) -> ResearchError:
    return ResearchError("invalid_input", f"URL rejected: {message}")


def normalize_public_url(url: str) -> str:
    """URL publik yang aman di-fetch, atau ResearchError(invalid_input)."""
    raw = url.strip()
    if not raw or _FORBIDDEN_CHARS.search(raw):
        raise _bad("empty or contains spaces, control characters, or backslashes")
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    if parts.scheme.lower() not in {"http", "https"}:
        raise _bad("only http and https are allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise _bad("credentials in URLs are not allowed")
    try:
        port = parts.port
    except ValueError:
        raise _bad("malformed port") from None
    standard = {"http": 80, "https": 443}[parts.scheme.lower()]
    if port is not None and port != standard:
        # Port lain bisa menjangkau layanan host sendiri lewat IP publiknya (review #52).
        raise _bad("only the standard http/https ports are allowed")
    port = None
    host = _ascii_host((parts.hostname or "").rstrip(".").lower())
    _check_host(host)
    netloc = host if port is None else f"{host}:{port}"
    if ":" in host:
        netloc = f"[{host}]" if port is None else f"[{host}]:{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def _ascii_host(host: str) -> str:
    """Nama domain internasional (IDN) ke bentuk punycode agar Host/SNI bisa dikirim."""
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise _bad("invalid international domain name") from None


def _check_host(host: str) -> None:
    if not host:
        raise _bad("missing host")
    if "%" in host:
        raise _bad("IPv6 zone ids are not allowed")
    address = _literal_ip(host)
    if address is not None:
        if not _is_public(address):
            raise _bad("private, loopback, or reserved address")
        return
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        raise _bad("local or internal host")
    if "." not in host:
        raise _bad("host without a dot")


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if _LEGACY_IPV4.match(host):
        # Ejaan IPv4 lawas (desimal, oktal, heksa, bagian kurang dari empat) diperlakukan sebagai
        # IP: socket.inet_aton memahaminya, jadi resolver sistem juga akan.
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            raise _bad("malformed IPv4 address") from None
    return None


_EMBEDS_IPV4 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("::/96"))


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Global, termasuk alamat IPv4 yang tertanam di IPv6 (mapped, NAT64, 6to4, kompatibel)."""
    if not address.is_global:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        embedded = address.ipv4_mapped or address.sixtofour
        if embedded is not None and not embedded.is_global:
            return False
        if any(address in net for net in _EMBEDS_IPV4):
            return False
    return True


def public_addresses(host: str, resolver: Resolver = _system_resolver) -> list[str]:
    """Alamat host yang sudah divalidasi global; fetcher memin koneksi ke alamat pertama."""
    literal = _literal_ip(host)
    if literal is not None:
        if not _is_public(literal):
            raise _bad("private, loopback, or reserved address")
        return [str(literal)]
    try:
        addresses = list(dict.fromkeys(a.split("%", 1)[0] for a in resolver(host)))
    except OSError:
        raise ResearchError("upstream_error", f"cannot resolve {host}") from None
    if not addresses:
        raise ResearchError("upstream_error", f"cannot resolve {host}")
    for address in addresses:
        if not _is_public(ipaddress.ip_address(address)):
            raise _bad(f"{host} resolves to a non-public address")
    return addresses


def ensure_resolves_public(host: str, resolver: Resolver = _system_resolver) -> None:
    """Semua alamat hasil resolve harus global (nama host yang menunjuk ke jaringan internal)."""
    public_addresses(host, resolver)


def host_matches(url: str, domains: Iterable[str]) -> bool:
    """Host hasil parse cocok persis atau subdomain sungguhan (bukan substring, R10)."""
    try:
        parts = urlsplit(url if "://" in url else "https://" + url)
        port_ok = parts.port is None or parts.port > 0
    except ValueError:
        return False
    if parts.scheme.lower() not in {"http", "https"} or "@" in parts.netloc or not port_ok:
        return False
    host = (parts.hostname or "").rstrip(".").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def scrub(text: str) -> str:
    """Hapus userinfo URL dan nilai parameter yang tampak rahasia dari pesan dan diagnostik."""
    cleaned = _USERINFO.sub(r"\1[redacted]@", text)
    return _SECRET_PARAM.sub(r"\1[redacted]", cleaned)


def with_query(url: str, params: dict[str, str]) -> str:
    """Tambahkan parameter sebagai query string ter-encode, tidak pernah disambung mentah."""
    parts = urlsplit(url)
    query = [*parse_qsl(parts.query, keep_blank_values=True), *params.items()]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def looks_secret_param(name: str) -> bool:
    return bool(_SECRET_KEYS.search(name))


def literal_address(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Literal IP (termasuk ejaan IPv4 lawas) atau None; ejaan rusak = ResearchError."""
    return _literal_ip(host)


def is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Global dan tidak menyembunyikan IPv4 non-global (dipakai juga oleh kanal browser, B65)."""
    return _is_public(address)


def is_local_name(host: str) -> bool:
    """Nama host lokal/internal/metadata yang dikenal; tidak perlu di-resolve untuk ditolak."""
    return host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES) or "." not in host
