"""Klien signer untuk venue Solana (#130). Tidak pernah menyentuh kunci.

Semua kegagalan bersifat fail-closed: tidak ada jawaban, jawaban rusak, atau penolakan
menjadi exception; pemanggil tidak boleh mengirim transaksi tanpa `signed_tx`.
"""

import json
import os
import socket
import stat
from pathlib import Path
from typing import Any, cast

from taos.config.profile import ProfilePaths
from taos.signer.paths import signer_paths
from taos.signer.protocol import ENCODING, MAX_REPLY_BYTES, SignContext
from taos.unixsock import send_request

DEFAULT_TIMEOUT_S = 5.0


class SignerUnavailableError(RuntimeError):
    """Signer tidak berjalan, tidak menjawab, atau jawabannya tidak terbaca."""


class SignerRejectedError(RuntimeError):
    """Signer menolak transaksi; `reason` berasal dari kebijakan signer."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"signer rejected the transaction: {reason}")
        self.reason = reason


class SignerClient:
    def __init__(self, socket_path: Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self._path = socket_path
        self._timeout_s = timeout_s

    @classmethod
    def for_profile(
        cls, paths: ProfilePaths, *, timeout_s: float = DEFAULT_TIMEOUT_S
    ) -> "SignerClient":
        return cls(signer_paths(paths).socket, timeout_s=timeout_s)

    def pubkey(self) -> str:
        reply = self._call({"op": "pubkey"})
        value = reply.get("pubkey")
        if not isinstance(value, str):
            raise SignerUnavailableError("signer sent no pubkey")
        return value

    def sign(self, unsigned_tx_b64: str, context: SignContext) -> str:
        """Transaksi bertanda tangan (base64), atau SignerRejectedError."""
        request: dict[str, Any] = {
            "op": "sign",
            "tx": unsigned_tx_b64,
            "context": context.to_json(),
        }
        reply = self._call(request)
        signed = reply.get("signed_tx")
        if isinstance(signed, str) and signed:
            return signed
        raise SignerRejectedError(str(reply.get("rejected", "no reason given")))

    def _call(self, request: dict[str, Any]) -> dict[str, Any]:
        _check_socket(self._path)
        payload = (json.dumps(request, separators=(",", ":")) + "\n").encode(ENCODING)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(self._timeout_s)
                sock.connect(str(self._path))
                send_request(sock, payload)
                line = sock.makefile("rb").readline(MAX_REPLY_BYTES + 1)
        except (OSError, TimeoutError) as exc:
            raise SignerUnavailableError(f"signer did not answer: {type(exc).__name__}") from None
        return _parse_reply(line)


def _parse_reply(line: bytes) -> dict[str, Any]:
    if not line or len(line) > MAX_REPLY_BYTES:
        raise SignerUnavailableError("signer sent no reply or an oversized reply")
    try:
        body = json.loads(line.decode(ENCODING))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SignerUnavailableError("signer sent an unreadable reply") from None
    if not isinstance(body, dict):
        raise SignerUnavailableError("signer sent an unreadable reply")
    return cast("dict[str, Any]", body)


def _check_socket(path: Path) -> None:
    """Hanya socket milik user ini: proses lain tidak boleh menyamar sebagai signer."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise SignerUnavailableError("signer is not running (no socket)") from None
    if not stat.S_ISSOCK(info.st_mode):
        raise SignerUnavailableError(f"{path.name} is not a socket")
    if info.st_uid != os.geteuid():
        raise SignerUnavailableError(f"{path.name} is owned by another user")
