"""Bagian `signer:` di `config.yaml` (F7-2, FR-SEC-04).

Hanya dibaca proses `taos signer`. Default-nya menolak semua transaksi: tanpa mint terdaftar,
tidak ada nilai yang boleh ditandatangani.
"""

import ipaddress
import re
from decimal import Decimal
from typing import Annotated, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_BASE58_ADDRESS = r"^[1-9A-HJ-NP-Za-km-z]{32,44}$"


def _reject_float(value: object) -> object:
    if isinstance(value, float):
        raise ValueError("float is not allowed for financial values; write it as a number in YAML")
    return value


_Amount = Annotated[Decimal, BeforeValidator(_reject_float)]

# Diverifikasi terhadap konstanta solders (system_program.ID, compute_budget.ID, token.ID) dan
# IDL Jupiter v6 (jup-ag/jupiter-cpi); test `test_default_program_ids` menjaga angka ini.
JUPITER_V6 = "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"
COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111"
ASSOCIATED_TOKEN = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"  # noqa: S105 - alamat publik
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"  # noqa: S105 - alamat program publik
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"  # noqa: S105 - alamat publik
SYSTEM = "11111111111111111111111111111111"
DEFAULT_PROGRAMS = (JUPITER_V6, COMPUTE_BUDGET, ASSOCIATED_TOKEN, TOKEN, TOKEN_2022, SYSTEM)
WRAPPED_SOL_MINT = "So11111111111111111111111111111111111111112"
DEFAULT_QUOTE_URL = "https://lite-api.jup.ag/swap/v1/quote"
# RPC publik devnet (jalur uji B45). Swap mainnet wajib menyetel RPC mainnet sendiri; tanpa itu
# ALT mainnet tidak ditemukan dan swap ditolak (fail-closed).
DEFAULT_RPC_URL = "https://api.devnet.solana.com"


class SignerMintConfig(BaseModel):
    model_config = _FROZEN

    mint: str = Field(pattern=_BASE58_ADDRESS, description="alamat mint SPL (base58)")
    decimals: int = Field(ge=0, le=18, strict=True, description="desimal token di chain")
    max_in_per_tx: _Amount = Field(gt=0, description="jumlah masuk maks per transaksi (unit token)")
    max_in_per_day: _Amount = Field(
        gt=0, description="jumlah masuk maks per hari UTC (unit token), dihitung dari log signer"
    )
    token_2022: bool = Field(
        default=False,
        description=(
            "mint Token-2022; hanya untuk mint TANPA transfer hook/transfer fee/permanent delegate"
        ),
    )

    @model_validator(mode="after")
    def _day_covers_one_tx(self) -> Self:
        if self.max_in_per_day < self.max_in_per_tx:
            raise ValueError("max_in_per_day must be >= max_in_per_tx")
        if self.token_2022 and self.mint == WRAPPED_SOL_MINT:
            raise ValueError("wrapped SOL is a Token-program mint; token_2022 must be false")
        return self


class SignerConfig(BaseModel):
    model_config = _FROZEN

    mints: dict[str, SignerMintConfig] = Field(
        default_factory=dict[str, SignerMintConfig],
        description="mint yang boleh disentuh signer, per simbol (kosong = tolak semua)",
    )
    allowed_programs: tuple[str, ...] = Field(
        default=DEFAULT_PROGRAMS,
        description="program yang boleh dipanggil di instruksi tingkat atas",
    )
    max_compute_unit_price_micro_lamports: int = Field(
        default=1_000_000,
        ge=0,
        le=100_000_000,
        strict=True,
        description="fee prioritas maks (micro-lamport per compute unit)",
    )
    max_compute_unit_limit: int = Field(
        default=1_400_000, gt=0, le=1_400_000, strict=True, description="compute unit maks"
    )
    request_timeout_s: int = Field(
        default=5, ge=1, le=60, strict=True, description="batas waktu total satu koneksi klien"
    )
    allow_swap: bool = Field(
        default=False,
        description="izinkan swap (mati = hanya transfer_self; tunggu keputusan uji mainnet)",
    )
    max_slippage_bps: int = Field(
        default=100,
        ge=0,
        le=1000,
        strict=True,
        description="min_out tx wajib >= quote acuan signer x (1 - bps/10000)",
    )
    quote_url: str = Field(
        default=DEFAULT_QUOTE_URL,
        pattern=r"^https://",
        description="endpoint quote Jupiter yang dipakai signer sebagai acuan (hanya baca)",
    )
    quote_timeout_s: int = Field(
        default=5, ge=1, le=30, strict=True, description="batas waktu total quote acuan"
    )
    rpc_url: str = Field(
        default=DEFAULT_RPC_URL,
        pattern=r"^https://",
        description="RPC Solana milik signer untuk membaca address lookup table (hanya baca)",
    )
    rpc_timeout_s: int = Field(
        default=5, ge=1, le=30, strict=True, description="batas waktu total baca ALT per permintaan"
    )
    max_fee_lamports_per_day: int = Field(
        default=20_000_000,
        ge=0,
        strict=True,
        description="fee prioritas + fee dasar + rent ATA maks per hari UTC (lamport)",
    )
    allowed_peer_uids: tuple[int, ...] = Field(
        default=(),
        description="uid proses yang boleh memakai socket (kosong = uid signer sendiri)",
    )
    allow_unverified_peer: bool = Field(
        default=False,
        description="HANYA dev: izinkan klien bila OS tidak bisa memberi kredensial peer",
    )
    allow_private_endpoints: bool = Field(
        default=False,
        description=(
            "izinkan rpc_url/quote_url ke localhost/alamat privat (mis. node RPC sendiri); "
            "operator wajib memastikan endpoint itu tepercaya"
        ),
    )
    max_logged_rejections_per_minute: int = Field(
        default=60,
        ge=1,
        le=10_000,
        strict=True,
        description="baris penolakan maks per menit di log keputusan (sisanya dihitung saja)",
    )

    @model_validator(mode="after")
    def _addresses_valid(self) -> Self:
        mints = [m.mint for m in self.mints.values()]
        if len(set(mints)) != len(mints):
            raise ValueError("signer.mints lists the same mint twice")
        bad = [p for p in self.allowed_programs if not _is_base58(p)]
        if bad:
            raise ValueError(f"signer.allowed_programs has invalid addresses: {bad}")
        for name in ("rpc_url", "quote_url"):
            _check_endpoint(name, getattr(self, name), self.allow_private_endpoints)
        return self


def _check_endpoint(name: str, url: str, allow_private: bool) -> None:
    """Review L6: tanpa kredensial di URL; host lokal/privat hanya dengan flag eksplisit."""
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError(f"signer.{name} must not contain credentials (user:password@)")
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError(f"signer.{name} has no host")
    if not allow_private and _is_private_host(host):
        raise ValueError(
            f"signer.{name} points to a local/private host; set allow_private_endpoints: true "
            "only for an RPC you operate and trust"
        )


def _is_private_host(host: str) -> bool:
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not address.is_global


def _is_base58(value: str) -> bool:
    return re.fullmatch(_BASE58_ADDRESS, value) is not None
