"""Deflated Sharpe Ratio (Bailey & López de Prado, 2014), ditulis dari rumus terbitan.

Pertanyaan: seberapa mungkin Sharpe hasil backtest itu nyata, mengingat strategi ini dipilih dari
`trials` percobaan? Makin banyak konfigurasi dicoba, makin tinggi Sharpe terbaik yang muncul hanya
karena kebetulan (`expected_max_sharpe`). DSR = probabilitas Sharpe teramati melampaui patokan itu,
dengan koreksi skewness dan kurtosis return serta panjang sampel.

Sharpe di sini per trade (rata-rata / simpangan baku sampel return per trade), tanpa anualisasi:
DSR tidak bergantung pada skala selama patokan dan sampel memakai satuan yang sama. Ini statistik,
bukan uang, jadi `float` (stdlib `statistics.NormalDist`); keluaran JSON berupa teks desimal.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Literal

__all__ = ["DeflatedSharpe", "deflated_sharpe", "expected_max_sharpe", "sharpe_probability"]

EULER_GAMMA = 0.5772156649015329
MIN_OBSERVATIONS = 3
_NORMAL = NormalDist()

VarianceSource = Literal["given", "estimated"]


@dataclass(frozen=True)
class DeflatedSharpe:
    sharpe: float | None  # per trade
    benchmark: float  # ekspektasi Sharpe maksimum di antara `trials` percobaan tanpa edge
    probability: float | None  # DSR; None bila sampel terlalu pendek/datar
    trials: int
    observations: int
    skewness: float | None
    kurtosis: float | None  # non-excess (normal = 3)
    variance_source: VarianceSource

    def to_dict(self) -> dict[str, object]:
        return {
            "sharpe": _fmt(self.sharpe),
            "benchmark": _fmt(self.benchmark),
            "probability": _fmt(self.probability),
            "trials": self.trials,
            "observations": self.observations,
            "skewness": _fmt(self.skewness),
            "kurtosis": _fmt(self.kurtosis),
            "variance_source": self.variance_source,
        }


def _fmt(value: float | None) -> str | None:
    return None if value is None else f"{value:.4f}"


def expected_max_sharpe(trials: int, variance: float) -> float:
    """E[max Sharpe] dari `trials` percobaan independen tanpa edge, varians Sharpe `variance`."""
    if trials <= 1 or variance <= 0:
        return 0.0
    first = _NORMAL.inv_cdf(1 - 1 / trials)
    second = _NORMAL.inv_cdf(1 - 1 / (trials * math.e))
    return math.sqrt(variance) * ((1 - EULER_GAMMA) * first + EULER_GAMMA * second)


def sharpe_probability(
    sharpe: float, observations: int, skewness: float, kurtosis: float, *, benchmark: float
) -> float:
    """P(Sharpe sebenarnya > benchmark) = Phi((SR - SR0) sqrt(T-1) / sqrt(spread)).

    spread = 1 - g3 SR + (g4 - 1)/4 SR^2, g3 = skewness, g4 = kurtosis non-excess.

    Suku di bawah akar <= 0 berarti momen tak masuk akal: fail-closed 0.
    """
    spread = 1 - skewness * sharpe + (kurtosis - 1) / 4 * sharpe * sharpe
    if spread <= 0 or observations < 2:
        return 0.0
    z = (sharpe - benchmark) * math.sqrt(observations - 1) / math.sqrt(spread)
    return _NORMAL.cdf(z)


def _moments(returns: Sequence[float]) -> tuple[float, float, float, float] | None:
    """(Sharpe, skewness, kurtosis, simpangan baku); None bila datar."""
    n = len(returns)
    mean = math.fsum(returns) / n
    m2 = math.fsum((r - mean) ** 2 for r in returns) / n
    if m2 <= 0:
        return None
    sd = math.sqrt(m2 * n / (n - 1))
    m3 = math.fsum((r - mean) ** 3 for r in returns) / n
    m4 = math.fsum((r - mean) ** 4 for r in returns) / n
    return mean / sd, m3 / m2**1.5, m4 / m2**2, sd


def deflated_sharpe(
    returns: Sequence[float], *, trials: int, trial_sharpe_var: float | None = None
) -> DeflatedSharpe:
    """DSR atas return per trade.

    `trial_sharpe_var` = varians Sharpe antar percobaan bila diketahui. Bila tidak, dipakai varians
    penaksir Sharpe sendiri, (1 - g3 SR + (g4-1)/4 SR^2) / (T-1): skala wajar bila percobaan
    berasal dari data yang sama, dan tidak butuh Sharpe tiap percobaan (yang tidak disimpan).
    """
    n = len(returns)
    count = max(1, trials)
    source: VarianceSource = "given" if trial_sharpe_var is not None else "estimated"
    moments = _moments(returns) if n >= MIN_OBSERVATIONS else None
    if moments is None:
        var = trial_sharpe_var if trial_sharpe_var is not None else 0.0
        return DeflatedSharpe(None, expected_max_sharpe(count, var), None, count, n, None, None,
                              source)  # fmt: skip
    sharpe, skew, kurt, _ = moments
    var = (
        trial_sharpe_var
        if trial_sharpe_var is not None
        else _estimator_variance(sharpe, skew, kurt, n)
    )
    benchmark = expected_max_sharpe(count, var)
    probability = sharpe_probability(sharpe, n, skew, kurt, benchmark=benchmark)
    return DeflatedSharpe(sharpe, benchmark, probability, count, n, skew, kurt, source)


def _estimator_variance(sharpe: float, skew: float, kurt: float, n: int) -> float:
    spread = 1 - skew * sharpe + (kurt - 1) / 4 * sharpe * sharpe
    return (spread if spread > 0 else 1.0) / (n - 1)
