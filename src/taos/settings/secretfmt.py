"""Bentuk nilai rahasia yang boleh di-set dari web (U4a, B61). Murni; pesan TIDAK memuat nilai.

Menolak apa pun yang bisa menyelinap keluar dari satu baris `.env` (newline, kutip, `#`, `$`,
backslash, spasi) dan `=` kecuali di query string dua rahasia URL. Nilai ditulis berkutip tunggal.
"""

import ipaddress
import re
import socket
from typing import Final
from urllib.parse import urlsplit

from taos.config.secrets import KNOWN_SECRETS

MAX_LEN = 512
_FORBIDDEN = frozenset(" \t\r\n\v\f'\"\\#$`")
_TOKEN = re.compile(r"[A-Za-z0-9_.-]{20,200}")
_RULES: Final[dict[str, tuple[re.Pattern[str], str]]] = {
    "anthropic_key": (re.compile(r"sk-ant-[A-Za-z0-9_-]{20,200}"), "must start with sk-ant-"),
    "token": (_TOKEN, "must be 20..200 letters/digits/_.-"),
    "binance_key": (re.compile(r"[A-Za-z0-9]{64}"), "must be 64 letters/digits"),
    "telegram_token": (re.compile(r"[0-9]{5,12}:[A-Za-z0-9_-]{30,50}"),
                       "must look like <digits>:<token>"),
    "github_token": (re.compile(r"(ghp_|gho_|ghs_|github_pat_)[A-Za-z0-9_]{20,255}"),
                     "must be a GitHub token (ghp_/gho_/ghs_/github_pat_)"),
    "evm_address": (re.compile(r"0x[0-9a-fA-F]{40}"), "must be 0x + 40 hex"),
    "hex_key": (re.compile(r"(0x)?[0-9a-fA-F]{64}"), "must be 64 hex (optional 0x)"),
    "shared_secret": (re.compile(r"[A-Za-z0-9_.~+/-]{32,256}"),
                      "must be 32..256 of letters/digits/_.~+/-"),
}  # fmt: skip
# Urutan = KNOWN_SECRETS (diuji); dashboard memakai daftar ini tanpa mengimpor modul `.env`.
FORMATS: Final[dict[str, str]] = {
    "ANTHROPIC_API_KEY": "anthropic_key", "OPENAI_API_KEY": "token",
    "BINANCE_API_KEY": "binance_key", "BINANCE_API_SECRET": "binance_key",
    "TELEGRAM_BOT_TOKEN": "telegram_token", "GITHUB_TOKEN": "github_token",
    "BRAVE_API_KEY": "token", "HYPERLIQUID_ACCOUNT_ADDRESS": "evm_address",
    "HYPERLIQUID_API_WALLET_KEY": "hex_key", "SOLANA_RPC_URL": "https_url",
    "HEARTBEAT_URL": "https_url", "WEBHOOK_SECRET": "shared_secret",
}  # fmt: skip
FEATURES: Final[dict[str, tuple[str, ...]]] = {
    "ANTHROPIC_API_KEY": ("llm_anthropic",), "OPENAI_API_KEY": ("llm_openai_compat",),
    "BINANCE_API_KEY": ("venue_binance",), "BINANCE_API_SECRET": ("venue_binance",),
    "TELEGRAM_BOT_TOKEN": ("telegram",), "GITHUB_TOKEN": ("research_github",),
    "BRAVE_API_KEY": ("research_brave",), "HYPERLIQUID_ACCOUNT_ADDRESS": ("venue_hyperliquid",),
    "HYPERLIQUID_API_WALLET_KEY": ("venue_hyperliquid",), "SOLANA_RPC_URL": ("solana_rpc",),
    "HEARTBEAT_URL": ("heartbeat",), "WEBHOOK_SECRET": ("webhook",),
}  # fmt: skip
# Review L3: kunci venue (akses dana) tidak di-set dari web saat profil live/live_micro; operator
# memakai CLI/shell (catatan B61). Unset tetap boleh (pencabutan darurat).
VENUE_SECRETS: Final = frozenset(
    name for name, features in FEATURES.items()
    if any(f.startswith("venue_") or f == "solana_rpc" for f in features)
)  # fmt: skip
LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".localdomain")
_URL_PATH = re.compile(r"[A-Za-z0-9._~/%:@+,;!-]*")
_URL_QUERY = re.compile(r"[A-Za-z0-9._~/%:@+,;!=&-]*")


class SecretFormatError(ValueError):
    """Nilai tidak berbentuk benar. Pesan hanya menyebut nama dan aturannya."""


def check_value(name: str, value: object) -> str:
    if name not in KNOWN_SECRETS or name not in FORMATS:
        raise SecretFormatError("unknown secret name")
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_LEN:
        raise SecretFormatError(f"{name} must be 1..{MAX_LEN} characters")
    if any(c in _FORBIDDEN or ord(c) < 32 or ord(c) == 127 for c in value):
        raise SecretFormatError(f"{name} contains spaces, newlines, quotes or one of # $ \\ `")
    code = FORMATS[name]
    if code == "https_url":
        _check_url(name, value)
        return value
    if "=" in value:
        raise SecretFormatError(f"{name} must not contain '='")
    pattern, rule = _RULES[code]
    if not pattern.fullmatch(value):
        raise SecretFormatError(f"{name} {rule}")
    return value


def _local_host(host: str) -> bool:
    """Review L3: host lokal (nama atau literal IP dalam rentang non-global, termasuk bentuk
    lama `inet_aton` seperti `2130706433`, `0x7f000001`, `127.1`). Literal IPv6 sudah ditolak
    pola host (tanpa `:`). Nama publik yang resolve ke alamat privat tidak tertangkap di sini."""
    if host == "localhost" or host.endswith(LOCAL_SUFFIXES):
        return True
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return False  # bukan literal IPv4: nama host
    return not ipaddress.IPv4Address(packed).is_global


def _check_url(name: str, value: str) -> None:
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise SecretFormatError(f"{name} must be an https URL") from None
    host = parts.hostname or ""
    if parts.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]{1,253}", host) or parts.fragment:
        raise SecretFormatError(f"{name} must be an https URL without #fragment")
    if parts.username or parts.password or (port is not None and not 0 < port < 65536):
        raise SecretFormatError(f"{name} must not carry user:password")
    if _local_host(host):
        raise SecretFormatError(f"{name} must point to a public host (no private, loopback,"
                                " link-local or local-network address)")  # fmt: skip
    if not _URL_PATH.fullmatch(parts.path) or not _URL_QUERY.fullmatch(parts.query):
        raise SecretFormatError(f"{name} has characters not allowed in a URL ('=' only in ?query)")
