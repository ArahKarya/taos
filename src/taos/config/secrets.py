"""Rahasia profil dari `.env` (FR-SEC-01).

`.env` hanya boleh berisi rahasia yang dikenal, dengan izin file 600 atau lebih ketat. Nilainya
hanya keluar lewat `Secrets.get`, tidak pernah lewat `repr`/`str`/pesan error, dan langsung
didaftarkan ke filter redaksi log.
"""

import re
import stat
from pathlib import Path
from types import MappingProxyType
from typing import Final

from dotenv import dotenv_values

from taos.config.schema import TaosConfig
from taos.obs.logging import register_secret

KNOWN_SECRETS: Final = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "BINANCE_API_KEY",
    "BINANCE_API_SECRET",
    "TELEGRAM_BOT_TOKEN",
    # Opsional untuk toolset research (#24): batas laju GitHub lebih tinggi, pencarian web.
    "GITHUB_TOKEN",
    "BRAVE_API_KEY",
    # Hyperliquid (F6L, B38): alamat akun utama + private key API wallet (agent) akun itu.
    "HYPERLIQUID_ACCOUNT_ADDRESS",
    "HYPERLIQUID_API_WALLET_KEY",
    # Solana live (F7-3, review #130 M4): URL RPC penyedia berkunci (`rpc_url_env`).
    "SOLANA_RPC_URL",
    # Dead-man heartbeat (FR-SCH-06): URL ping biasanya memuat token rahasia.
    "HEARTBEAT_URL",
    # Webhook masuk (B54): rahasia bersama HMAC, minimal 32 karakter.
    "WEBHOOK_SECRET",
)
_LLM_SECRETS: Final = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai_compat": ("OPENAI_API_KEY",),
}
_EXCHANGE_SECRETS: Final = {
    "binance": ("BINANCE_API_KEY", "BINANCE_API_SECRET"),
    "hyperliquid": ("HYPERLIQUID_ACCOUNT_ADDRESS", "HYPERLIQUID_API_WALLET_KEY"),
}
# Private key hex bisa tercetak tanpa `0x` atau dengan huruf lain (mis. oleh pustaka tanda
# tangan); semua bentuk itu didaftarkan agar redaksi tidak bergantung pada pola umum saja.
_HEX_KEY_SECRETS: Final = frozenset({"HYPERLIQUID_API_WALLET_KEY"})


class SecretsError(Exception):
    """`.env` tidak ada, izinnya terlalu longgar, atau berisi kunci yang bukan rahasia."""


class MissingSecretError(SecretsError):
    def __init__(self, name: str) -> None:
        super().__init__(f"secret {name} is not set in the profile .env")


class Secrets:
    """Penampung rahasia read-only. Hanya nama yang terlihat di `repr`."""

    __slots__ = ("_values",)
    _values: MappingProxyType[str, str]

    def __init__(self, values: dict[str, str]) -> None:
        object.__setattr__(self, "_values", MappingProxyType(dict(values)))

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("Secrets is immutable")

    @classmethod
    def empty(cls) -> "Secrets":
        return cls({})

    def get(self, name: str) -> str:
        if name not in KNOWN_SECRETS:
            raise KeyError(f"unknown secret name: {name}")
        value = self._values.get(name)
        if not value:
            raise MissingSecretError(name)
        return value

    def has(self, name: str) -> bool:
        return bool(self._values.get(name))

    def available(self) -> frozenset[str]:
        return frozenset(name for name, value in self._values.items() if value)

    def only(self, names: frozenset[str]) -> "Secrets":
        """Salinan yang hanya memuat `names`: komponen tanpa hak atas kunci lain (mis. papan
        pipeline, B57) tidak pernah memegang kunci venue maupun token bot."""
        return Secrets({k: v for k, v in self._values.items() if k in names})

    def __repr__(self) -> str:
        return f"Secrets(available={sorted(self.available())})"

    __str__ = __repr__


def check_env_permissions(path: Path) -> None:
    """Gagal jika group/other punya akses apa pun ke `.env`."""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        raise SecretsError(f".env not found: {path}") from None
    if mode & 0o077:
        raise SecretsError(
            f".env permissions are {mode:03o}, must be 600 or stricter; run: chmod 600 {path}"
        )


# Nama yang aman dicetak di pesan error: tampak seperti nama variabel, bukan token panjang.
_PRINTABLE_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,31}")


def load_secrets(path: Path) -> Secrets:
    check_env_permissions(path)
    # dotenv_values tidak menyentuh os.environ, jadi rahasia tidak bocor ke subprocess.
    raw = dotenv_values(path, interpolate=False)
    rejected = {key: value for key, value in raw.items() if key not in KNOWN_SECRETS}
    if rejected:
        _register_rejected(rejected)
        raise SecretsError(_rejected_message(rejected))
    values = {key: value for key, value in raw.items() if value}
    for name, value in values.items():
        for variant in _redaction_variants(name, value):
            register_secret(variant)
    return Secrets(values)


def _redaction_variants(name: str, value: str) -> frozenset[str]:
    if name not in _HEX_KEY_SECRETS:
        return frozenset({value})
    bare = value.strip().removeprefix("0x").removeprefix("0X")
    return frozenset({value, bare, bare.lower(), bare.upper()})


def _register_rejected(rejected: dict[str, str | None]) -> None:
    # Baris tanpa '=' (mis. key yang ditempel begitu saja) muncul sebagai nama kunci; nilai
    # dan nama yang tak dikenal sama-sama diperlakukan sebagai rahasia.
    for key, value in rejected.items():
        register_secret(key)
        if value:
            register_secret(value)


def _rejected_message(rejected: dict[str, str | None]) -> str:
    named = sorted(key for key in rejected if _PRINTABLE_NAME.fullmatch(key))
    hidden = len(rejected) - len(named)
    parts = [f".env may only contain the secrets {list(KNOWN_SECRETS)}"]
    if named:
        parts.append(f"move {named} to config.yaml")
    if hidden:
        parts.append(f"{hidden} line(s) are not KEY=value with a known key (not shown)")
    return "; ".join(parts)


def llm_secrets(config: TaosConfig) -> frozenset[str]:
    """Rahasia provider LLM (utama dan fallback) untuk config ini."""
    needed: set[str] = set(_LLM_SECRETS.get(config.llm.provider, ()))
    if config.llm.fallback is not None:
        needed.update(_LLM_SECRETS.get(config.llm.fallback.provider, ()))
    return frozenset(needed)


def required_secrets(config: TaosConfig) -> frozenset[str]:
    """Rahasia yang dibutuhkan config ini (dipakai `taos doctor`)."""
    needed: set[str] = set(llm_secrets(config))
    for venue in config.venues.values():
        if venue.type == "ccxt" and venue.exchange is not None:
            needed.update(_EXCHANGE_SECRETS.get(venue.exchange, ()))
        if venue.type == "solana" and venue.rpc_url_env is not None:
            needed.add(venue.rpc_url_env)
    if config.gateway.telegram.allowed_user_ids:
        needed.add("TELEGRAM_BOT_TOKEN")
    if config.webhook.enabled:
        needed.add("WEBHOOK_SECRET")
    return frozenset(needed)
