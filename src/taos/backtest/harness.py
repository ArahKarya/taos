"""Harness backtest penuh (F8, B48): sweep parameter dan walk-forward di atas `run_backtest`.

Setiap run memakai `run_backtest` apa adanya (journal SQLite di memori yang baru, Risk Engine dan
OMS yang sama dengan `taos run`), jadi run saling lepas. Candle dimuat sekali oleh pemanggil dan
dibagi ke semua run. Modul ini memuat sweep dan menjadi pintu masuk bagi seleksi
(`harness_select`), eksekusi (`harness_exec`), dan walk-forward (`harness_walk`).
"""

from collections.abc import Sequence
from dataclasses import replace

from taos.backtest.engine import run_backtest
from taos.backtest.grid import Variant, format_params
from taos.backtest.harness_coverage import SHORT_HISTORY, period_gaps
from taos.backtest.harness_exec import MAX_JOBS, RunFn, Runner, slice_data
from taos.backtest.harness_results import SweepResult, SweepRow
from taos.backtest.harness_select import (
    DEFAULT_MAX_DRAWDOWN,
    MANY_COMBINATIONS,
    MIN_TRADES,
    HarnessError,
    Objective,
    multiple_testing,
    parse_objective,
    score,
    script_note,
    select_best,
)
from taos.backtest.harness_walk import (
    WalkForwardPlan,
    oos_metrics,
    plan_windows,
    run_walkforward,
    stitch,
)
from taos.backtest.results import BacktestData, BacktestOptions
from taos.config.schema import TaosConfig
from taos.skills.schema import StrategySpec

__all__ = [
    "DEFAULT_MAX_DRAWDOWN",
    "MANY_COMBINATIONS",
    "MAX_JOBS",
    "MIN_TRADES",
    "HarnessError",
    "Objective",
    "RunFn",
    "WalkForwardPlan",
    "oos_metrics",
    "parse_objective",
    "plan_windows",
    "run_sweep",
    "run_walkforward",
    "score",
    "select_best",
    "slice_data",
    "stitch",
]


def run_sweep(  # noqa: PLR0913 - varian, data, periode, objektif, eksekusi
    variants: Sequence[Variant],
    config: TaosConfig,
    data: BacktestData,
    options: BacktestOptions,
    objective: Objective,
    *,
    jobs: int = 1,
    run: RunFn = run_backtest,
    skipped: tuple[str, ...] = (),
) -> SweepResult:
    # Posisi terbuka di akhir periode ditutup dengan biaya, seperti di walk-forward (review M1).
    closing = replace(options, close_at_end=True)
    with Runner(data, jobs=jobs, run=run) as runner:
        results = runner.batch([v.strategy for v in variants], config, closing)
    rows = tuple(
        SweepRow(v.params, r, score(r.metrics, objective))
        for v, r in zip(variants, results, strict=True)
    )
    best = select_best([r.metrics for r in results], objective)
    spec = variants[0].strategy.spec
    return SweepResult(
        strategy=spec.name,
        decision_mode=spec.decision_mode,
        options=options,
        objective=objective.name,
        max_drawdown_pct=objective.max_drawdown_pct,
        min_trades=objective.min_trades,
        rows=rows,
        best=best,
        skipped=skipped,
        warnings=(
            *_sweep_warnings(rows, best, objective, spec.decision_mode),
            *_history_warnings(data, spec, options),
        ),
    )


def _history_warnings(
    data: BacktestData, spec: StrategySpec, options: BacktestOptions
) -> list[str]:
    """Sweep menilai satu periode: riwayat pendek tidak dilewati, tetapi diperingatkan."""
    gaps = period_gaps(data, spec.symbols, spec.timeframe, (options.start, options.end))
    return [f"{gap} ({SHORT_HISTORY})" for gap in gaps]


def _sweep_warnings(
    rows: Sequence[SweepRow], best: int | None, objective: Objective, mode: str
) -> list[str]:
    warnings = [
        "IN-SAMPLE: every set was chosen and scored on the same period; this table is not a"
        " performance estimate (use `taos backtest walkforward`)"
    ]
    warnings.extend(multiple_testing(len(rows)))
    if best is None:
        warnings.append(f"no parameter set met the objective ({objective.describe()})")
    else:
        trades = rows[best].result.metrics.trades
        if trades < MIN_TRADES:
            warnings.append(
                f"best set ({format_params(rows[best].params)}) made {trades} trades,"
                f" fewer than {MIN_TRADES} trades: too few to be meaningful"
            )
    if mode != "script":
        warnings.append(script_note(mode))
    return warnings
