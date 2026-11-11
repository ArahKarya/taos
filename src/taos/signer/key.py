"""Memuat kunci wallet signer. Satu-satunya tempat kunci dibaca (test arsitektur menjaganya).

Format file yang diterima: string base58 dari secret 64 byte, atau array JSON 64 bilangan
(keluaran `solana-keygen`). Isi file tidak pernah masuk ke pesan error, `repr`, atau log; semua
bentuk teksnya didaftarkan ke filter redaksi begitu terbaca.
"""

import json
import os
import stat
from pathlib import Path
from typing import cast

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.signature import Signature

from taos.obs.logging import register_secret

_MAX_KEY_FILE_BYTES = 4096
_SECRET_LEN = 64
_NOT_JSON_ARRAY = "signer key file is not a valid JSON array (content not shown)"


class SignerKeyError(Exception):
    """File kunci tidak ada, izinnya longgar, atau isinya tidak valid (isi tidak ditampilkan)."""


class WalletKey:
    """Pembungkus Keypair: hanya pubkey yang terlihat; `str(Keypair)` membocorkan secret."""

    __slots__ = ("_keypair",)
    _keypair: Keypair

    def __init__(self, keypair: Keypair) -> None:
        object.__setattr__(self, "_keypair", keypair)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("WalletKey is immutable")

    @property
    def pubkey(self) -> Pubkey:
        return self._keypair.pubkey()

    def sign_message(self, message: bytes) -> Signature:
        return self._keypair.sign_message(message)

    def signer(self) -> Keypair:
        """Keypair untuk `VersionedTransaction(message, [..])`; jangan disimpan di tempat lain."""
        return self._keypair

    def __repr__(self) -> str:
        return f"WalletKey(pubkey={self.pubkey})"

    __str__ = __repr__

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("WalletKey cannot be pickled")


def _check_info(info: os.stat_result, path: Path) -> None:
    """File biasa milik user ini, tanpa akses group/other (600 atau lebih ketat)."""
    if not stat.S_ISREG(info.st_mode):
        raise SignerKeyError(f"signer key file must be a regular file (not a symlink): {path}")
    if info.st_uid != os.geteuid():
        raise SignerKeyError(f"signer key file is owned by another user: {path}")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise SignerKeyError(
            f"signer key file permissions are {mode:03o}, must be 600 or stricter; "
            f"run: chmod 600 {path}"
        )


def _read_key_file(path: Path) -> bytes:
    """Buka tanpa mengikuti symlink lalu periksa fd yang sama (tanpa celah TOCTOU, L1).

    O_NONBLOCK agar FIFO yang ditanam tidak membuat start menggantung.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise SignerKeyError(f"signer key file not found: {path}") from None
    except OSError:
        # ELOOP (symlink) dan sejenisnya.
        raise SignerKeyError(
            f"signer key file must be a regular file (not a symlink): {path}"
        ) from None
    try:
        _check_info(os.fstat(fd), path)
        raw = _read_bounded(fd)
    finally:
        os.close(fd)
    if len(raw) > _MAX_KEY_FILE_BYTES:
        raise SignerKeyError("signer key file is too large (content not shown)")
    return raw


def _read_bounded(fd: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while size <= _MAX_KEY_FILE_BYTES:
        chunk = os.read(fd, _MAX_KEY_FILE_BYTES + 1 - size)
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


def load_signer_key(path: Path) -> WalletKey:
    raw = _read_key_file(path)
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        raise SignerKeyError("signer key file is not text (content not shown)") from None
    register_secret(text)
    secret = _parse_secret(text)
    keypair = _keypair_from(secret)
    for variant in (bytes(keypair).hex(), str(keypair)):
        register_secret(variant)
    return WalletKey(keypair)


def _parse_secret(text: str) -> bytes:
    if text.startswith("["):
        return _parse_json_array(text)
    try:
        keypair = Keypair.from_base58_string(text)
    except (ValueError, TypeError):
        raise SignerKeyError(
            "signer key file is neither a base58 secret nor a JSON byte array (content not shown)"
        ) from None
    return bytes(keypair)


def _parse_json_array(text: str) -> bytes:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise SignerKeyError(
            "signer key file is not a valid JSON array (content not shown)"
        ) from None
    if not isinstance(value, list):
        raise SignerKeyError(_NOT_JSON_ARRAY)
    items = cast("list[object]", value)
    if len(items) != _SECRET_LEN or not all(_is_byte(item) for item in items):
        raise SignerKeyError("signer key JSON must hold 64 integers 0-255 (content not shown)")
    return bytes(cast("list[int]", items))


def _is_byte(item: object) -> bool:
    return isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 255


def _keypair_from(secret: bytes) -> Keypair:
    if len(secret) != _SECRET_LEN:
        raise SignerKeyError("signer key must be 64 bytes (content not shown)")
    try:
        keypair = Keypair.from_bytes(secret)
    except (ValueError, TypeError):
        raise SignerKeyError("signer key bytes are invalid (content not shown)") from None
    if bytes(keypair.pubkey()) != secret[32:]:
        # Separuh kedua secret adalah pubkey; tidak cocok = file rusak atau disunting.
        raise SignerKeyError("signer key public half does not match its secret (content not shown)")
    return keypair
