"""Klien RPC untuk CLI: `DaemonUnavailableError` bila tidak ada daemon yang menjawab."""

import json
import os
import socket
import stat
from pathlib import Path
from typing import Any, cast

from taos.rpc.protocol import ENCODING, MAX_LINE, encode
from taos.unixsock import send_request

DEFAULT_TIMEOUT_S = 5


class DaemonUnavailableError(RuntimeError):
    """Tidak ada daemon, koneksi ditolak, atau tidak menjawab dalam batas waktu."""


class NoDaemonError(DaemonUnavailableError):
    """Tidak ada socket sama sekali: tidak ada daemon ber-RPC (bukan daemon yang macet)."""


class RemoteError(RuntimeError):
    """Daemon menjawab dengan error (permintaan ditolak)."""


def call(
    path: Path,
    method: str,
    params: dict[str, object] | None = None,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    owner: int | None = None,
) -> dict[str, Any]:
    """Jawaban JSON daemon (struktur bebas: Any disengaja di batas protokol).

    `owner`: uid pemilik socket yang diharapkan (bawaan: user ini). Dashboard yang berjalan
    sebagai user lain (U3, B60) memberi uid pemilik folder profil = user daemon."""
    request = encode({"method": method, "params": params or {}})
    line = _exchange(path, request, timeout_s, os.geteuid() if owner is None else owner)
    try:
        reply = json.loads(line.decode(ENCODING))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DaemonUnavailableError("daemon sent an unreadable reply") from None
    if not isinstance(reply, dict):
        raise DaemonUnavailableError("daemon sent an unreadable reply")
    body = cast("dict[str, Any]", reply)
    if not body.get("ok"):
        raise RemoteError(str(body.get("error", "request failed")))
    result = body.get("result")
    return cast("dict[str, Any]", result) if isinstance(result, dict) else {"value": result}


def _exchange(path: Path, request: bytes, timeout_s: float, owner: int) -> bytes:
    _check_socket(path, owner)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout_s)
            sock.connect(str(path))
            send_request(sock, request)
            line = sock.makefile("rb").readline(MAX_LINE + 1)
    except ConnectionRefusedError:
        # Socket basi dari daemon yang mati (SIGKILL): tidak ada yang mendengarkan.
        raise NoDaemonError("stale daemon socket; no daemon is listening") from None
    except (OSError, TimeoutError) as exc:
        raise DaemonUnavailableError(f"daemon did not answer: {type(exc).__name__}") from None
    if not line:
        raise DaemonUnavailableError("daemon closed the connection without a reply")
    return line


def _check_socket(path: Path, owner: int) -> None:
    """Hanya socket milik `owner` (bukan symlink atau berkas yang ditanam orang lain)."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise NoDaemonError("no daemon socket") from None
    if not stat.S_ISSOCK(info.st_mode):
        raise DaemonUnavailableError(f"{path.name} is not a socket")
    if info.st_uid != owner:
        raise DaemonUnavailableError(f"{path.name} is owned by another user")
    if info.st_mode & 0o002:
        raise DaemonUnavailableError(f"{path.name} is writable by everyone; refusing to use it")
