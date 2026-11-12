"""Aturan jaringan bersama config: host http polos tepercaya, nama Host DNS."""

import ipaddress
from typing import Annotated

from pydantic import Field

TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def trusted_plain_host(host: str) -> bool:
    """Loopback atau Tailscale (terenkripsi WireGuard): satu-satunya tempat HTTP polos aman."""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address in TAILSCALE_RANGE


# Nama DNS (huruf kecil), mis. `pi.tailnet-abc.ts.net`; bukan IP, bukan wildcard.
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HostName = Annotated[str, Field(pattern=rf"^{_HOST_LABEL}(?:\.{_HOST_LABEL})*$", max_length=253)]
