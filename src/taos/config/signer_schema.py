"""Bagian `signer:` di `config.yaml` (F7-2, FR-SEC-04).

Hanya dibaca proses `taos signer`. Default-nya menolak semua transaksi: tanpa mint terdaftar,
tidak ada nilai yang boleh ditandatangani.
"""

import re
from decimal import Decimal
from typing import Annotated, Self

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


class SignerMintConfig(BaseModel):
    model_config = _FROZEN

    mint: str = Field(pattern=_BASE58_ADDRESS, description="alamat mint SPL (base58)")
    decimals: int = Field(ge=0, le=18, strict=True, description="desimal token di chain")
    max_in_per_tx: _Amount = Field(gt=0, description="jumlah masuk maks per transaksi (unit token)")
    max_in_per_day: _Amount = Field(
        gt=0, description="jumlah masuk maks per hari UTC (unit token), dihitung dari log signer"
    )

    @model_validator(mode="after")
    def _day_covers_one_tx(self) -> Self:
        if self.max_in_per_day < self.max_in_per_tx:
            raise ValueError("max_in_per_day must be >= max_in_per_tx")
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
        default=5, ge=1, le=60, strict=True, description="batas waktu satu permintaan klien"
    )

    @model_validator(mode="after")
    def _addresses_valid(self) -> Self:
        mints = [m.mint for m in self.mints.values()]
        if len(set(mints)) != len(mints):
            raise ValueError("signer.mints lists the same mint twice")
        bad = [p for p in self.allowed_programs if not _is_base58(p)]
        if bad:
            raise ValueError(f"signer.allowed_programs has invalid addresses: {bad}")
        return self


def _is_base58(value: str) -> bool:
    return re.fullmatch(_BASE58_ADDRESS, value) is not None
