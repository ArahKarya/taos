"""Penjaga permintaan sebelum autentikasi: Host allowlist dan Fetch Metadata (review #138 M2).

DNS rebinding membuat browser mengirim nama domain penyerang di `Host`, tidak pernah literal IP;
karena itu Host berupa nama hanya diterima bila `localhost` atau ada di `dashboard.allowed_hosts`
(mis. nama MagicDNS Tailscale).
"""

import ipaddress
from collections.abc import Sequence
from typing import Literal

from taos.config.net import TAILSCALE_RANGE, TAILSCALE_V6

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


def host_allowed(
    header: str | None, bound: str, allowed: Sequence[str], *, loopback_names: bool = True
) -> bool:
    """`loopback_names=False` (mode tailnet tanpa `trust_loopback`): `localhost` dan literal
    loopback tidak lagi otomatis sah; Host harus IP bind atau nama di `allowed_hosts`."""
    if not header:
        return False
    name = _host_name(header)
    if name == "localhost":
        return loopback_names
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return name in allowed
    bound_address = ipaddress.ip_address(bound)
    if address == bound_address:
        return True
    # Bind wildcard (hanya dengan --allow-wildcard): literal IP mana pun bukan rebinding.
    return loopback_names and (address.is_loopback or _is_wildcard(bound_address))


def cross_site(fetch_site: str | None) -> bool:
    """Header dikirim browser modern; `cross-site` berarti halaman situs lain memicu request."""
    return (fetch_site or "").strip().lower() == "cross-site"


def document_navigation(mode: str | None, dest: str | None) -> bool:
    """Navigasi tingkat atas (tautan diketuk): bukan fetch, iframe, atau subresource.

    Tautan dari aplikasi/situs lain tiba sebagai `cross-site` + `navigate` + `document`. Situs
    asal tidak bisa membaca jawabannya, jadi rute yang tidak memuat data boleh melayaninya.
    """
    return (mode or "").strip().lower() == "navigate" and (dest or "").strip().lower() == "document"


type Verdict = Literal["accept", "exclude", "reject"]


def _address(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def tailnet_verdict(
    peer: str, local: str | None, allowed_peers: Sequence[str], *, trust_loopback: bool
) -> Verdict:
    """Mode `tailnet` (B58): hanya alamat peer SOCKET (tidak pernah X-Forwarded-For dkk.).

    - `reject` (ditutup diam-diam): bukan Tailscale; atau loopback / alamat socket dashboard
      sendiri (= proses lokal Pi: harness agent, proxy, daemon tunnel) tanpa `trust_loopback`.
    - `exclude` (403 ramah): perangkat tailnet yang tidak ada di `allowed_peers`.
    - `accept`: selain itu.
    """
    address = _address(peer)
    if address is None:
        return "reject"
    own = _address(local) if local else None
    if address.is_loopback or (own is not None and address == own):
        return "accept" if trust_loopback else "reject"
    if address not in TAILSCALE_RANGE and address not in TAILSCALE_V6:
        return "reject"
    if allowed_peers and all(address != _address(p) for p in allowed_peers):
        return "exclude"
    return "accept"
