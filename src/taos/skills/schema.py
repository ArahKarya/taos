"""Frontmatter `SKILL.md` (PRD 11.4) untuk strategi dari pustaka bawaan (F2-8, B18).

Sinyal, stop, dan sizing hanya boleh merujuk blok bawaan; skrip strategi tetap tidak dieksekusi
(B32). Semua model frozen dan menolak kunci tak dikenal, agar salah ketik tidak diam-diam
mengubah perilaku strategi.

Sumber sinyal (B9, B52): pemicu `script` (ema_cross, rsi_reversion, breakout,
bollinger_reversion, donchian_breakout, macd_cross), filter `regime`
(deterministik), dan `event` (dari kanal riset, diklasifikasi model aux; filter atau pemicu).
`regime` dan `event` berperan filter tidak pernah membuka posisi sendiri.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from taos.marketdata.source import TIMEFRAMES
from taos.skills.schema_extra import (
    BollingerReversion,
    DonchianBreakout,
    MacdCross,
    VolTarget,
    decimal_text,
)

__all__ = [
    "BollingerReversion",
    "DonchianBreakout",
    "MacdCross",
    "VolTarget",
]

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


Ratio = Annotated[Decimal, Field(gt=0, lt=1)]
Side = Literal["long", "short"]


class Regime(BaseModel):
    """Filter regime pasar (B52) dari candle tertutup; tidak pernah membuka posisi sendiri.

    Setiap komponen yang diisi harus setuju (irisan): tren (close vs EMA dan kemiringan EMA)
    mengizinkan satu arah, volatilitas (peringkat ATR) dan efisiensi gerak (range vs tren)
    mengizinkan keduanya atau tidak sama sekali.
    """

    model_config = _STRICT
    type: Literal["regime"]
    trend_ema: int | None = Field(default=None, ge=2, le=500)
    trend_slope_bars: int = Field(default=5, ge=1, le=100)
    atr_period: int = Field(default=14, ge=2, le=200)
    vol_lookback: int | None = Field(default=None, ge=10, le=1000)
    vol_min_pct: Annotated[Decimal, Field(ge=0, le=100, strict=True)] = Decimal(0)
    vol_max_pct: Annotated[Decimal, Field(ge=0, le=100, strict=True)] = Decimal(100)
    er_period: int | None = Field(default=None, ge=2, le=500)
    er_min: Annotated[Ratio, Field(strict=True)] = Decimal("0.3")
    # Funding perps (persen per jam, sama dengan monitor `funding_abs_gte`): long dilarang bila
    # funding > batas (long membayar terlalu mahal), short dilarang bila funding < -batas.
    funding_max_pct_hour: Annotated[Decimal, Field(gt=0, le=10, strict=True)] | None = None

    @field_validator("vol_min_pct", "vol_max_pct", "er_min", "funding_max_pct_hour", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> object:
        return _decimal_text(value)

    @model_validator(mode="after")
    def _usable(self) -> "Regime":
        if not self._components():
            raise ValueError(
                "regime needs at least one of trend_ema, vol_lookback, er_period,"
                " funding_max_pct_hour"
            )
        if self.vol_min_pct >= self.vol_max_pct:
            raise ValueError("regime needs vol_min_pct < vol_max_pct")
        return self

    def _components(self) -> list[object]:
        parts = (self.trend_ema, self.vol_lookback, self.er_period, self.funding_max_pct_hour)
        return [p for p in parts if p is not None]


class EventSource(BaseModel):
    """Feed riset publik untuk sumber `event`; host-nya wajib ada di allowlist kanal (B53)."""

    model_config = _STRICT
    channel: Literal["rss", "calendar"]
    url: str = Field(pattern=r"^https://[A-Za-z0-9.-]+(/[^\s]*)?$", max_length=500)


class EventSignal(BaseModel):
    """Berita/makro yang diklasifikasi model aux (B52, diperbarui). Hanya MENGONFIRMASI pemicu
    script, baik `role: filter` maupun `role: trigger`: event tidak pernah membuka posisi sendiri
    dan tidak pernah memicu keluar; strategi wajib punya pemicu script. Ukuran dan stop tetap
    dihitung kode, order tetap lewat RiskEngine -> OMS. Event kedaluwarsa, tanpa kunci LLM, atau
    budget habis = tidak ada konfirmasi dan strategi tidak masuk (fail-closed)."""

    model_config = _STRICT
    type: Literal["event"]
    role: Literal["filter", "trigger"] = "filter"
    sources: tuple[EventSource, ...] = Field(min_length=1, max_length=5)
    # Masuk ke prompt klasifikasi: pola sempit, bukan teks bebas.
    topic: str = Field(default="", max_length=120, pattern=r"^[A-Za-z0-9 ,./()_-]*$")
    min_confidence: Annotated[Decimal, Field(gt=0, le=1, strict=True)] = Decimal("0.6")
    ttl_minutes: int = Field(default=240, ge=5, le=1440)
    refresh_minutes: int = Field(default=60, ge=5, le=1440)

    @field_validator("min_confidence", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> object:
        return _decimal_text(value)


_decimal_text = decimal_text


ScriptSignal = (
    EmaCross | RsiReversion | Breakout | BollingerReversion | DonchianBreakout | MacdCross
)
AnySignal = ScriptSignal | Regime | EventSignal
SignalSpec = Annotated[AnySignal, Field(discriminator="type")]


def is_filter(signal: AnySignal) -> bool:
    """Filter hanya membatasi sisi yang boleh DIBUKA; tidak pernah memicu masuk atau keluar.

    `event` selalu filter/konfirmasi apa pun `role`-nya (B52, diperbarui): LLM tidak pernah
    memutuskan sendiri."""
    return isinstance(signal, (Regime, EventSignal))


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


SizingSpec = Annotated[RiskPerTrade | FixedPct | VolTarget, Field(discriminator="type")]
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

    @model_validator(mode="after")
    def _has_trigger(self) -> "StrategySpec":
        if all(is_filter(s) for s in self.signals):
            raise ValueError(
                "signals need at least one script trigger (ema_cross, rsi_reversion, breakout,"
                " bollinger_reversion, donchian_breakout, macd_cross);"
                " regime and event only confirm and never open a position"
            )
        if sum(isinstance(s, EventSignal) for s in self.signals) > 1:
            raise ValueError("at most one event signal per strategy (LLM cost)")
        return self

    @property
    def lookback(self) -> int:
        """Jumlah candle tertutup yang dibutuhkan semua blok untuk satu keputusan."""
        needs = [_signal_lookback(s) for s in self.signals]
        if isinstance(self.stop, AtrStop):
            needs.append(self.stop.period + 2)
        if isinstance(self.sizing, VolTarget):
            needs.append(self.sizing.period + 2)
        return max(needs) + 2


_SCRIPT_LOOKBACK: dict[type, Callable[[Any], int]] = {
    EmaCross: lambda s: s.slow + 1,
    RsiReversion: lambda s: s.period + 2,
    Breakout: lambda s: s.lookback + 1,
    BollingerReversion: lambda s: s.period + 2,
    DonchianBreakout: lambda s: s.entry_lookback + 1,
    MacdCross: lambda s: s.slow + s.signal,
}


def _signal_lookback(signal: AnySignal) -> int:
    if isinstance(signal, Regime):
        return _regime_lookback(signal)
    return _SCRIPT_LOOKBACK.get(type(signal), lambda _s: 1)(signal)  # event tidak membaca candle


def _regime_lookback(spec: Regime) -> int:
    needs = [1]
    if spec.trend_ema is not None:
        needs.append(spec.trend_ema + spec.trend_slope_bars + 1)
    if spec.vol_lookback is not None:
        needs.append(spec.atr_period + spec.vol_lookback + 1)
    if spec.er_period is not None:
        needs.append(spec.er_period + 1)
    return max(needs)
