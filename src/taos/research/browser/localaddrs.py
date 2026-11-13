"""Alamat antarmuka milik mesin ini (review R2 L6).

Host dengan IP publik di antarmukanya sendiri (VPS) bisa dijangkau lewat alamat itu pada port
80/443, dan alamat itu lolos pemeriksaan "global". Penjaga alamat menolaknya juga.

Hanya sumber yang tidak memakai netlink: unit systemd membatasi `RestrictAddressFamilies` ke
AF_UNIX/AF_INET/AF_INET6, jadi `socket.if_nameindex()` gagal di sana. IPv4: nama dari
`/sys/class/net` + ioctl SIOCGIFADDR; IPv6: `/proc/net/if_inet6`. Di luar Linux (macOS dev) daftar
kosong: target produksi adalah Linux.
"""

import contextlib
import fcntl
import ipaddress
import os
import socket
import struct
import sys

_SIOCGIFADDR = 0x8915
SYS_NET = "/sys/class/net"
IF_INET6 = "/proc/net/if_inet6"


def interface_addresses(sys_net: str = SYS_NET, if_inet6: str = IF_INET6) -> frozenset[str]:
    """Semua alamat (teks kanonis) di antarmuka mesin ini; kosong bila tidak bisa dibaca."""
    if not sys.platform.startswith("linux"):
        return frozenset()
    return frozenset({*_ipv4(sys_net), *_ipv6(if_inet6)})


def _ipv4(sys_net: str) -> set[str]:
    try:
        names = os.listdir(sys_net)
    except OSError:
        return set()
    found: set[str] = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for name in names:
            request = struct.pack("256s", name.encode("utf-8")[:15])
            with contextlib.suppress(OSError):  # antarmuka tanpa IPv4
                reply = fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, request)
                found.add(socket.inet_ntoa(reply[20:24]))
    return found


def _ipv6(path: str) -> set[str]:
    try:
        with open(path, encoding="ascii") as handle:
            return parse_if_inet6(handle.read())
    except (OSError, UnicodeError):
        return set()


def parse_if_inet6(text: str) -> set[str]:
    """Kolom pertama tiap baris `/proc/net/if_inet6` = 32 digit heksa alamat IPv6."""
    found: set[str] = set()
    for line in text.splitlines():
        field = line.split(" ", 1)[0].strip()
        if len(field) != 32:
            continue
        with contextlib.suppress(ValueError):
            found.add(str(ipaddress.IPv6Address(int(field, 16))))
    return found
