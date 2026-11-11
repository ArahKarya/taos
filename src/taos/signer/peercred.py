"""uid proses di ujung lain socket Unix (review #133 H1a).

Linux: `SO_PEERCRED` (struct ucred: pid, uid, gid). macOS/BSD: `getpeereid(3)` lewat ctypes.
None = OS tidak bisa memberi kredensial; server lalu menolak kecuali mode dev diizinkan.
"""

import ctypes
import ctypes.util
import socket
import struct
import sys

_UCRED = struct.Struct("3i")


def peer_uid(sock: socket.socket) -> int | None:
    if sys.platform.startswith("linux"):
        return _linux_peer_uid(sock)
    return _bsd_peer_uid(sock)


def _linux_peer_uid(sock: socket.socket) -> int | None:
    option = getattr(socket, "SO_PEERCRED", None)
    if option is None:
        return None
    try:
        raw = sock.getsockopt(socket.SOL_SOCKET, option, _UCRED.size)
    except OSError:
        return None
    _pid, uid, _gid = _UCRED.unpack(raw)
    return uid


def _bsd_peer_uid(sock: socket.socket) -> int | None:
    name = ctypes.util.find_library("c")
    if name is None:
        return None
    libc = ctypes.CDLL(name, use_errno=True)
    getpeereid = getattr(libc, "getpeereid", None)
    if getpeereid is None:
        return None
    uid, gid = ctypes.c_uint32(), ctypes.c_uint32()
    if getpeereid(sock.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
        return None
    return int(uid.value)
