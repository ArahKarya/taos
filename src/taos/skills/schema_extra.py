"""Blok strategi tambahan: sinyal `bollinger_reversion`, `donchian_breakout`, `macd_cross` dan
sizing `vol_target`. Dipisah dari `schema.py` agar file tetap ringkas; `schema` mengekspor ulang.

Sama seperti blok lain: frozen, kunci tak dikenal ditolak, angka desimal tidak boleh float.
"""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

STRICT = ConfigDict(frozen=True, extra="forbid")
Positive = Annotated[Decimal, Field(gt=0)]
Percent = Annotated[Decimal, Field(gt=0, le=100)]


def decimal_text(value: object) -> object:
    """Angka rasio dari YAML/JSON: int dan teks diterima, float ditolak (CLAUDE.md aturan 3)."""
    if isinstance(value, (bool, float)):
        raise ValueError("use a quoted decimal string, not a float")
    if isinstance(value, (int, str)):
        try:
            return Decimal(str(value).strip())
        except ArithmeticError:
            raise ValueError("not a decimal number") from None
    return value


class BollingerReversion(BaseModel):
    """Long saat close MENEMBUS ke bawah pita bawah (reversi ke rata-rata); bearish saat close
    menembus ke atas pita atas (di perps dengan `sides` yang mengizinkan: buka short). Posisi
    keluar saat close kembali ke pita tengah (`exit: middle`) atau mencapai pita sisi lawan."""

    model_config = STRICT
    type: Literal["bollinger_reversion"]
    period: int = Field(default=20, ge=2, le=500)
    std_mult: Positive = Decimal(2)
    exit: Literal["middle", "opposite"] = "middle"

    @field_validator("std_mult", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> object:
        return decimal_text(value)


class DonchianBreakout(BaseModel):
    """Turtle: long saat close menembus high tertinggi `entry_lookback` candle; keluar saat close
    jebol low terendah `exit_lookback` candle (kanal keluar lebih pendek). Cermin untuk short:
    masuk saat jebol low `entry_lookback`, keluar saat menembus high `exit_lookback`."""

    model_config = STRICT
    type: Literal["donchian_breakout"]
    entry_lookback: int = Field(ge=2, le=500)
    exit_lookback: int = Field(ge=2, le=500)

    @model_validator(mode="after")
    def _ordered(self) -> "DonchianBreakout":
        if self.exit_lookback > self.entry_lookback:
            raise ValueError("donchian_breakout needs exit_lookback <= entry_lookback")
        return self


class MacdCross(BaseModel):
    """Long saat garis MACD memotong ke atas garis sinyal; keluar saat memotong ke bawah.
    `zero_filter: with_trend` hanya mengizinkan MASUK searah tanda MACD (long butuh MACD > 0,
    short butuh MACD < 0); keluar tidak pernah ditahan filter."""

    model_config = STRICT
    type: Literal["macd_cross"]
    fast: int = Field(default=12, ge=1)
    slow: int = Field(default=26, ge=2)
    signal: int = Field(default=9, ge=1)
    zero_filter: Literal["none", "with_trend"] = "none"

    @model_validator(mode="after")
    def _ordered(self) -> "MacdCross":
        if self.fast >= self.slow:
            raise ValueError("macd_cross needs fast < slow")
        return self


class VolTarget(BaseModel):
    """Ukuran = ekuitas x (target_pct / volatilitas per candle), dipotong ke `max_pct` ekuitas.

    Volatilitas per candle (% harga masuk): `atr` = ATR(period)/harga, `stdev` = simpangan baku
    return sederhana `period` candle. Hanya mengusulkan ukuran; R8/R19 dan batas lain tetap
    memotong di atasnya, dan `max_pct` tidak bisa melampaui 100% ekuitas.
    """

    model_config = STRICT
    type: Literal["vol_target"]
    target_pct: Percent
    max_pct: Percent
    method: Literal["atr", "stdev"] = "atr"
    period: int = Field(default=14, ge=2, le=500)

    @field_validator("target_pct", "max_pct", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> object:
        return decimal_text(value)
