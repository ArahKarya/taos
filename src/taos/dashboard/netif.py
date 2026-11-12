"""Pemeriksaan antarmuka Tailscale saat start mode tailnet (B58 review).

Alamat 100.64.0.0/10 adalah CGNAT: di jaringan lain (ISP, LAN kantor) alamat itu bisa ada di
antarmuka biasa. Mode tailnet hanya aman bila alamat bind benar-benar milik antarmuka Tailscale
(`tailscale0`). Di Linux daftar antarmuka dibaca lewat ioctl SIOCGIFADDR; di platform lain
(macOS, test) daftar tidak tersedia dan pemeriksaan dilewati dengan peringatan, tidak pernah
diam-diam lolos di Linux.
"""

import fcntl
import ipaddress
import os
import socket
import struct
import sys

from taos.config.net import TAILSCALE_RANGE

_SIOCGIFADDR = 0x8915


class InterfaceError(Exception):
    """Alamat bind mode tailnet bukan milik antarmuka Tailscale."""


_SYS_NET = "/sys/class/net"


def list_ipv4_interfaces() -> dict[str, str] | None:
    """{nama antarmuka: alamat IPv4}; None = platform ini tidak bisa mendaftar (bukan Linux).

    Nama antarmuka dibaca dari `/sys/class/net`, bukan `socket.if_nameindex()`: yang terakhir
    memakai netlink, dan unit systemd dashboard hanya mengizinkan AF_UNIX/AF_INET/AF_INET6
    (`RestrictAddressFamilies`), sehingga netlink gagal EAFNOSUPPORT dan dashboard tidak start.
    """
    if not sys.platform.startswith("linux"):
        return None
    try:
        names = sorted(os.listdir(_SYS_NET))
    except OSError as exc:
        raise InterfaceError(
            f"cannot list network interfaces ({type(exc).__name__}); refusing tailnet mode"
        ) from None
    found: dict[str, str] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for name in names:
            request = struct.pack("256s", name.encode("utf-8")[:15])
            try:
                reply = fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, request)
            except OSError:
                continue  # antarmuka tanpa IPv4
            found[name] = socket.inet_ntoa(reply[20:24])
    return found


def check_tailscale_bind(bind: str) -> str | None:
    """None = lolos/tidak relevan; teks = peringatan (platform tanpa daftar antarmuka).

    Raise `InterfaceError` bila di Linux alamat itu tidak ada di antarmuka mana pun atau ada di
    antarmuka yang namanya bukan `tailscale*`.
    """
    address = ipaddress.ip_address(bind)
    if address.is_loopback or address not in TAILSCALE_RANGE:
        return None
    interfaces = list_ipv4_interfaces()
    if interfaces is None:
        return (
            f"cannot list network interfaces on {sys.platform}; make sure {bind} belongs to the"
            " Tailscale interface"
        )
    owners = [name for name, ip in interfaces.items() if ip == bind]
    if not owners:
        raise InterfaceError(f"{bind} is not assigned to any interface; is tailscaled running?")
    if not any(name.startswith("tailscale") for name in owners):
        raise InterfaceError(
            f"{bind} belongs to {', '.join(owners)}, not a tailscale* interface; tailnet mode"
            " would trust a non-Tailscale network (100.64.0.0/10 is also used for CGNAT)"
        )
    return None
