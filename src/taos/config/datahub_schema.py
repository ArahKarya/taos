"""Skema `datahub:` profil: apa yang dijaga segar oleh job Data Hub (docs/data-hub.md).

Hanya operator yang mengubahnya (config.yaml); tidak ada tool agent/LLM maupun layar web yang
menulisnya (`settings.fields.CLI_ONLY`). Himpunan simbol = allowlist venue spot-Binance profil
ini + `extra_symbols`; bawaan aman: BTC/USDT lewat allowlist, lima timeframe.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

HubTimeframe = Literal["1m", "5m", "15m", "1h", "4h", "1d"]
HubSymbol = Annotated[str, Field(pattern=r"^[A-Z0-9]{1,20}/[A-Z0-9]{1,20}$")]
DEFAULT_TIMEFRAMES: tuple[HubTimeframe, ...] = ("1m", "15m", "1h", "4h", "1d")
MAX_EXTRA_SYMBOLS = 20


class DataHubConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = Field(
        default=True, description="job Data Hub di daemon profil ini (segarkan tiap 15 menit)"
    )
    auto_backfill: bool = Field(
        default=True,
        description="job juga mengisi riwayat yang belum ada (bertahap, prioritas rendah)",
    )
    timeframes: tuple[HubTimeframe, ...] = Field(
        default=DEFAULT_TIMEFRAMES, min_length=1, max_length=6, description="timeframe yang dijaga"
    )
    extra_symbols: tuple[HubSymbol, ...] = Field(
        default=(),
        max_length=MAX_EXTRA_SYMBOLS,
        description="simbol spot Binance tambahan di luar allowlist (BASE/QUOTE)",
    )

    @field_validator("timeframes", "extra_symbols")
    @classmethod
    def _unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate entries")
        return value
