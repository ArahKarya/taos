"""Seleksi set parameter untuk harness backtest (F8, B48): objektif, batas, dan peringatan bersama.

Set yang tidak layak tidak pernah dipilih: drawdown di atas batas, atau terlalu sedikit trade di
periode seleksi. Tanpa batas trade minimum, set yang kebetulan untung besar dari satu trade akan
menang seleksi, padahal hasilnya hampir seluruhnya keberuntungan (review F8, M3).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import cast, get_args

from taos.backtest.harness_results import ObjectiveName
from taos.eval.metrics import Metrics

__all__ = [
    "DEFAULT_MAX_DRAWDOWN",
    "MANY_COMBINATIONS",
    "MIN_TRADES",
    "HarnessError",
    "Objective",
    "multiple_testing",
    "parse_objective",
    "score",
    "script_note",
    "select_best",
]

MIN_TRADES = 10  # di bawah ini metrik per periode hampir seluruhnya noise
MANY_COMBINATIONS = 20  # mulai di sini peringatan multiple testing
DEFAULT_MAX_DRAWDOWN = Decimal(20)
_HUNDRED = Decimal(100)


class HarnessError(ValueError):
    """Sweep atau walk-forward tidak bisa dijalankan dengan parameter ini."""


@dataclass(frozen=True)
class Objective:
    """Kriteria seleksi. `min_trades=0` mematikan batas trade minimum secara eksplisit."""

    name: ObjectiveName = "return"
    max_drawdown_pct: Decimal = DEFAULT_MAX_DRAWDOWN
    min_trades: int = MIN_TRADES

    def __post_init__(self) -> None:
        if self.name not in get_args(ObjectiveName):
            choices = ", ".join(get_args(ObjectiveName))
            raise HarnessError(f"objective must be one of {choices}")
        if not (0 < self.max_drawdown_pct <= _HUNDRED):
            raise HarnessError("max drawdown must be between 0 and 100")
        if self.min_trades < 0:
            raise HarnessError("min trades must be 0 or more")

    def describe(self) -> str:
        return f"at least {self.min_trades} train trades, max drawdown <= {self.max_drawdown_pct}%"


def parse_objective(name: str, max_drawdown_pct: Decimal, min_trades: int) -> Objective:
    if name not in get_args(ObjectiveName):
        raise HarnessError(f"objective must be one of {', '.join(get_args(ObjectiveName))}")
    return Objective(cast("ObjectiveName", name), max_drawdown_pct, min_trades)


def score(metrics: Metrics, objective: Objective) -> Decimal | None:
    """Skor seleksi; None berarti set ini tidak layak dipilih."""
    if metrics.trades < objective.min_trades:
        return None
    if metrics.max_drawdown_pct > objective.max_drawdown_pct:
        return None
    if objective.name == "sharpe":
        return metrics.sharpe
    if objective.name == "expectancy":
        return metrics.expectancy
    return metrics.net_return_pct  # sudah setelah fee (dan biaya LLM, nol di backtest)


def select_best(candidates: Sequence[Metrics], objective: Objective) -> int | None:
    """Indeks skor tertinggi; seri dimenangkan urutan grid agar hasil deterministik."""
    best: int | None = None
    best_score: Decimal | None = None
    for index, metrics in enumerate(candidates):
        value = score(metrics, objective)
        if value is not None and (best_score is None or value > best_score):
            best, best_score = index, value
    return best


def multiple_testing(combinations: int) -> list[str]:
    if combinations < MANY_COMBINATIONS:
        return []
    return [
        f"multiple-testing: {combinations} combinations were tried; the best in-sample result"
        " is biased upward by the selection itself and is likely partly luck"
    ]


def script_note(mode: str) -> str:
    if mode == "script":
        return "decision_mode script: the strategy is its own script version (FR-EVAL-01)"
    return (
        f"decision_mode {mode}: only the script part was evaluated (FR-SKL-06); these results"
        " are the script-version baseline (FR-EVAL-01). The LLM version must beat it after LLM"
        " cost in paper/shadow A/B (FR-EVAL-04)"
    )
