"""Uid peer socket unix (review U3 L1): kredensial dari kernel, bukan dari isi permintaan.

Linux: `SO_PEERCRED` (`struct ucred {pid, uid, gid}`). macOS: `LOCAL_PEERCRED` (`struct xucred
{cr_version, cr_uid, ...}`, level `SOL_LOCAL` = 0). Platform lain: tidak ada mekanisme (`None`),
socket hanya dilindungi izin berkas (fallback pengembangan, bukan target deploy).

`rpc-ui.sock` hanya menerima uid 0, uid daemon sendiri, dan uid user dashboard (`taos-dash`, atau
`TAOS_DASHBOARD_USER`). User dashboard tidak ada = hanya 0 dan uid daemon.
"""

import contextlib
import os
import pwd
import socket
import struct
import sys

DASHBOARD_USER_ENV = "TAOS_DASHBOARD_USER"
_UCRED = struct.Struct("3i")
_SOL_LOCAL = 0
_LOCAL_PEERCRED = 0x001
_XUCRED_SIZE = 76  # u_int + uid_t + short (+pad) + gid_t[16]
_XUCRED_VERSION = 0


class PeerCredError(OSError):
    """Kernel tidak memberi uid peer pada platform yang seharusnya mendukung."""


def peercred_supported() -> bool:
    return sys.platform.startswith("linux") or sys.platform == "darwin"


def peer_uid(conn: socket.socket) -> int | None:
    """Uid proses di seberang koneksi; `None` = platform tanpa mekanisme (izin berkas saja)."""
    try:
        if sys.platform.startswith("linux"):
            raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)  # type: ignore[attr-defined,unused-ignore]
            return _UCRED.unpack(raw)[1]
        if sys.platform == "darwin":
            raw = conn.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED_SIZE)
            version, uid = struct.unpack_from("=II", raw)
            if version != _XUCRED_VERSION:
                raise PeerCredError("unexpected xucred version")
            return uid
    except (OSError, struct.error) as exc:
        raise PeerCredError(f"peer credentials unavailable ({type(exc).__name__})") from None
    return None


def dashboard_user(default: str) -> str:
    return os.environ.get(DASHBOARD_USER_ENV) or default


def ui_allowed_uids(user: str) -> frozenset[int]:
    """uid 0, uid daemon, dan uid `user` bila user itu ada di pwd."""
    allowed = {0, os.getuid()}
    with contextlib.suppress(KeyError):
        allowed.add(pwd.getpwnam(user).pw_uid)
    return frozenset(allowed)
