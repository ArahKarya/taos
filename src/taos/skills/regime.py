"""Sumber sinyal `regime` (B52): filter regime pasar deterministik atas candle TERTUTUP.

Hasilnya himpunan sisi yang boleh DIBUKA, bukan arah: regime tidak pernah memicu masuk atau
keluar. Komponen yang diisi digabung dengan irisan:

- tren: close terakhir di atas EMA(`trend_ema`) dan EMA tidak turun dibanding `trend_slope_bars`
  candle sebelumnya = hanya long; kebalikannya = hanya short; campuran = tidak ada.
- volatilitas: peringkat persentil ATR terakhir di antara `vol_lookback` ATR terakhir harus di
  dalam [`vol_min_pct`, `vol_max_pct`]; di luar pita = tidak ada sisi.
- range vs tren: efficiency ratio Kaufman |close_t - close_{t-n}| / jumlah |perubahan| atas
  `er_period` candle harus >= `er_min`; di bawahnya pasar dianggap range = tidak ada sisi.

- funding (perps): rate funding per jam (pecahan, dari venue) dalam persen. Di atas
  `funding_max_pct_hour` long dilarang (long membayar terlalu mahal); di bawah minus batas short
  dilarang. Funding tidak tersedia = tidak ada sisi (fail-closed). Nilainya DIBERIKAN pemanggil,
  bukan dibaca di sini, sehingga runner live dan backtest memakai fungsi yang sama.

Semua hitungan memakai `Decimal`. Data kurang = tidak ada sisi (fail-closed). Fungsi murni: hanya
candle yang diberikan yang dibaca, sehingga backtest dan paper melihat hal yang sama (FR-SKL-06).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise

from taos.domain.types import Candle
from taos.marketdata import indicators as ind
from taos.skills.schema import Regime, Side

BOTH: frozenset[Side] = frozenset({"long", "short"})
NONE: frozenset[Side] = frozenset()
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_HALF = Decimal("0.5")

_Part = tuple[frozenset[Side], str]


@dataclass(frozen=True)
class RegimeReading:
    allowed: frozenset[Side]
    rationale: str


def uses_funding(signals: Sequence[object]) -> bool:
    """Apakah ada filter regime dengan komponen funding (hanya valid di venue perps)."""
    return any(isinstance(s, Regime) and s.funding_max_pct_hour is not None for s in signals)


def evaluate_regime(
    spec: Regime, candles: Sequence[Candle], funding: Decimal | None = None
) -> RegimeReading:
    """`funding` = rate per jam sebagai pecahan (0.0001 = 0,01 %/jam); None = tidak tersedia."""
    allowed = BOTH
    reasons: list[str] = []
    checks: tuple[Callable[[Regime, Sequence[Candle]], _Part | None], ...] = (
        _trend,
        _volatility,
        _efficiency,
        lambda s, _c: _funding(s, funding),
    )
    for check in checks:
        part = check(spec, candles)
        if part is None:
            continue
        allowed &= part[0]
        reasons.append(part[1])
    verdict = "/".join(sorted(allowed)) if allowed else "blocked"
    return RegimeReading(allowed, f"regime {', '.join(reasons)} -> {verdict}")


def efficiency_ratio(closes: Sequence[Decimal]) -> Decimal:
    """Rasio efisiensi 0..1: 1 = bergerak lurus, 0 = bolak-balik atau diam."""
    path = sum((abs(b - a) for a, b in pairwise(closes)), _ZERO)
    if path == 0:
        return _ZERO
    return abs(closes[-1] - closes[0]) / path


def volatility_rank(series: Sequence[Decimal]) -> Decimal:
    """Peringkat persentil (0..100) nilai terakhir terhadap nilai sebelumnya di jendela.

    Nilai yang sama dihitung setengah (mid-rank): seri datar berperingkat 50, bukan 100.
    """
    current, others = series[-1], series[:-1]
    if not others:
        return Decimal(50)
    below = sum(1 for v in others if v < current)
    equal = sum(1 for v in others if v == current)
    return (Decimal(below) + _HALF * equal) * _HUNDRED / len(others)


def _trend(spec: Regime, candles: Sequence[Candle]) -> _Part | None:
    if spec.trend_ema is None:
        return None
    series = ind.ema([c.close for c in candles], spec.trend_ema)
    if len(series) <= spec.trend_slope_bars:
        return NONE, "not enough candles for trend"
    now, before = series[-1], series[-1 - spec.trend_slope_bars]
    close = candles[-1].close
    label = f"trend EMA{spec.trend_ema}={_fmt(now)}"
    if close > now >= before:
        return frozenset({"long"}), f"{label} uptrend"
    if close < now <= before:
        return frozenset({"short"}), f"{label} downtrend"
    return NONE, f"{label} mixed"


def _volatility(spec: Regime, candles: Sequence[Candle]) -> _Part | None:
    if spec.vol_lookback is None:
        return None
    series = ind.atr(candles, spec.atr_period)
    if len(series) < spec.vol_lookback:
        return NONE, "not enough candles for volatility"
    rank = volatility_rank(series[-spec.vol_lookback :])
    label = f"ATR{spec.atr_period} rank {_fmt(rank)}%"
    if spec.vol_min_pct <= rank <= spec.vol_max_pct:
        return BOTH, label
    band = f"{_fmt(spec.vol_min_pct)}-{_fmt(spec.vol_max_pct)}"
    return NONE, f"{label} outside {band}"


def _efficiency(spec: Regime, candles: Sequence[Candle]) -> _Part | None:
    if spec.er_period is None:
        return None
    if len(candles) < spec.er_period + 1:
        return NONE, "not enough candles for ER"
    ratio = efficiency_ratio([c.close for c in candles[-spec.er_period - 1 :]])
    label = f"ER{spec.er_period}={_fmt(ratio)}"
    if ratio >= spec.er_min:
        return BOTH, f"{label} trending"
    return NONE, f"{label} ranging"


def _funding(spec: Regime, funding: Decimal | None) -> _Part | None:
    limit = spec.funding_max_pct_hour
    if limit is None:
        return None
    if funding is None:
        return NONE, "funding unavailable (no side may open)"
    pct = funding * _HUNDRED
    label = f"funding {_fmt(pct)}%/h"
    allowed = BOTH
    if pct > limit:
        allowed = allowed - {"long"}
    if pct < -limit:
        allowed = allowed - {"short"}
    if allowed == BOTH:
        return BOTH, f"{label} within +-{_fmt(limit)}"
    return allowed, f"{label} outside +-{_fmt(limit)}"


def _fmt(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")).normalize(), "f")
