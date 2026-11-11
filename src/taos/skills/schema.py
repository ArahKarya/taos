"""Frontmatter `SKILL.md` (PRD 11.4) untuk strategi dari pustaka bawaan (F2-8, B18).

Sinyal, stop, dan sizing hanya boleh merujuk blok bawaan; skrip strategi sendiri (`scripts/`)
menyusul. Semua model frozen dan menolak kunci tak dikenal, agar salah ketik tidak diam-diam
mengubah perilaku strategi.
"""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from taos.marketdata.source import TIMEFRAMES

_STRICT = ConfigDict(frozen=True, extra="forbid")
Positive = Annotated[Decimal, Field(gt=0)]
Percent = Annotated[Decimal, Field(gt=0, le=100)]


class EmaCross(BaseModel):
    """Long saat EMA cepat memotong ke atas EMA lambat; keluar saat memotong ke bawah."""

    model_config = _STRICT
    type: Literal["ema_cross"]
    fast: int = Field(ge=1)
    slow: int = Field(ge=2)

    @model_validator(mode="after")
    def _ordered(self) -> "EmaCross":
        if self.fast >= self.slow:
            raise ValueError("ema_cross needs fast < slow")
        return self


class RsiReversion(BaseModel):
    """Long saat RSI di bawah `low` (jenuh jual); keluar saat di atas `high`."""

    model_config = _STRICT
    type: Literal["rsi_reversion"]
    period: int = Field(default=14, ge=2)
    low: Percent = Decimal(30)
    high: Percent = Decimal(70)

    @model_validator(mode="after")
    def _ordered(self) -> "RsiReversion":
        if self.low >= self.high:
            raise ValueError("rsi_reversion needs low < high")
        return self


class Breakout(BaseModel):
    """Long saat close menembus high tertinggi `lookback` candle; keluar saat jebol low terendah."""

    model_config = _STRICT
    type: Literal["breakout"]
    lookback: int = Field(ge=2, le=500)


SignalSpec = Annotated[EmaCross | RsiReversion | Breakout, Field(discriminator="type")]


class AtrStop(BaseModel):
    model_config = _STRICT
    type: Literal["atr_stop"]
    period: int = Field(default=14, ge=2)
    mult: Positive = Decimal(2)


class PctStop(BaseModel):
    model_config = _STRICT
    type: Literal["pct_stop"]
    pct: Annotated[Decimal, Field(gt=0, lt=100)]


StopSpec = Annotated[AtrStop | PctStop, Field(discriminator="type")]


class RiskPerTrade(BaseModel):
    """Ukuran = (ekuitas x pct%) / jarak stop; sejalan dengan R19."""

    model_config = _STRICT
    type: Literal["risk_per_trade"]
    pct: Percent


class FixedPct(BaseModel):
    """Ukuran = ekuitas x pct% / harga masuk."""

    model_config = _STRICT
    type: Literal["fixed_pct"]
    pct: Percent


SizingSpec = Annotated[RiskPerTrade | FixedPct, Field(discriminator="type")]
DecisionMode = Literal["script", "llm_filter", "llm_full"]
Symbol = Annotated[
    str, StringConstraints(pattern=r"^[A-Z0-9]{2,15}/[A-Z0-9]{2,10}(:[A-Z0-9]{2,10})?$")
]
VenueName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]


class StrategySpec(BaseModel):
    model_config = _STRICT

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    description: str = Field(min_length=1, max_length=300)
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    status: Literal["draft", "active", "watch", "archived"] = "draft"
    pinned: bool = False  # kurator tidak pernah mengubah strategi yang di-pin (FR-SKL-04)
    # Perps (F6, B36): arah yang boleh dibuka; selain `long` hanya sah di venue perps.
    sides: Literal["long", "short", "both"] = "long"
    leverage: Positive | None = None  # perps: leverage order pembuka (<= risk.max_leverage)
    created_by: Literal["operator", "agent"] = "operator"
    decision_mode: DecisionMode = "script"
    signals: tuple[SignalSpec, ...] = Field(min_length=1, max_length=5)
    stop: StopSpec
    sizing: SizingSpec
    # Pola ketat: nilai ini masuk ke prompt agent strategi lewat indeks (review #97, L3).
    symbols: tuple[Symbol, ...] = Field(min_length=1, max_length=20)
    venues: tuple[VenueName, ...] = Field(default=(), max_length=10)
    timeframe: str
    schedule: str = Field(min_length=9)
    risk_overrides: dict[str, Positive] = Field(default_factory=dict[str, Decimal])

    @model_validator(mode="after")
    def _known_timeframe(self) -> "StrategySpec":
        if self.timeframe not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {', '.join(sorted(TIMEFRAMES))}")
        return self

    @property
    def lookback(self) -> int:
        """Jumlah candle tertutup yang dibutuhkan semua blok untuk satu keputusan."""
        needs = [_signal_lookback(s) for s in self.signals]
        if isinstance(self.stop, AtrStop):
            needs.append(self.stop.period + 2)
        return max(needs) + 2


def _signal_lookback(signal: EmaCross | RsiReversion | Breakout) -> int:
    if isinstance(signal, EmaCross):
        return signal.slow + 1
    if isinstance(signal, RsiReversion):
        return signal.period + 2
    return signal.lookback + 1
