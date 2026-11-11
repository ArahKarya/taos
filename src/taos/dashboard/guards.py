"""Penjaga permintaan sebelum autentikasi: Host allowlist dan Fetch Metadata (review #138 M2).

DNS rebinding membuat browser mengirim nama domain penyerang di `Host`, tidak pernah literal IP;
karena itu Host berupa nama hanya diterima bila `localhost` atau ada di `dashboard.allowed_hosts`
(mis. nama MagicDNS Tailscale).
"""

import ipaddress
from collections.abc import Sequence

MAX_REQUEST_LINE = 8192
MAX_HEADER_BYTES = 16384


def _host_name(header: str) -> str:
    value = header.strip().lower()
    if value.startswith("["):
        return value[1 : value.find("]")] if "]" in value else value
    if value.count(":") == 1:
        value = value.split(":", 1)[0]
    return value.rstrip(".")


def _is_wildcard(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address.is_unspecified


def host_allowed(header: str | None, bound: str, allowed: Sequence[str]) -> bool:
    if not header:
        return False
    name = _host_name(header)
    if name == "localhost":
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return name in allowed
    bound_address = ipaddress.ip_address(bound)
    # Bind wildcard (hanya dengan --allow-wildcard): literal IP mana pun bukan rebinding.
    return address.is_loopback or address == bound_address or _is_wildcard(bound_address)


def cross_site(fetch_site: str | None) -> bool:
    """Header dikirim browser modern; `cross-site` berarti halaman situs lain memicu request."""
    return (fetch_site or "").strip().lower() == "cross-site"
