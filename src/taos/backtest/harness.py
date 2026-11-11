"""Harness backtest penuh (F8, B48): sweep parameter dan walk-forward di atas `run_backtest`.

Setiap run memakai `run_backtest` apa adanya (journal SQLite di memori yang baru, Risk Engine dan
OMS yang sama dengan `taos run`), jadi run saling lepas. Candle dimuat sekali oleh pemanggil dan
dibagi ke semua run.

Walk-forward: untuk setiap jendela, set parameter dipilih HANYA dari periode train, lalu dijalankan
di periode test berikutnya. Data untuk setiap run dipotong di akhir periodenya (`slice_data`), jadi
seleksi tidak bisa melihat candle test, bahkan bila mesin backtest suatu saat berubah. Kinerja yang
dilaporkan hanya kurva out-of-sample yang dijahit; angka in-sample hanya diagnostik.
"""

import multiprocessing
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast, get_args

from taos.backtest.engine import run_backtest
from taos.backtest.grid import Variant, format_params
from taos.backtest.harness_results import (
    ObjectiveName,
    SweepResult,
    SweepRow,
    WalkForwardResult,
    Window,
    WindowResult,
)
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult
from taos.config.schema import TaosConfig
from taos.domain.types import Candle
from taos.eval.metrics import EquityPoint, Metrics, buy_and_hold_pct, compute_metrics
from taos.marketdata.source import timeframe_delta
from taos.skills.loader import Strategy

__all__ = [
    "MANY_COMBINATIONS",
    "MIN_TRADES",
    "HarnessError",
    "Objective",
    "RunFn",
    "WalkForwardPlan",
    "parse_objective",
    "plan_windows",
    "run_sweep",
    "run_walkforward",
    "score",
    "select_best",
    "slice_data",
]

MIN_TRADES = 10  # di bawah ini metrik per periode hampir seluruhnya noise
MANY_COMBINATIONS = 20  # mulai di sini peringatan multiple testing
DEFAULT_MAX_DRAWDOWN = Decimal(20)
MAX_JOBS = 32
_BPS = Decimal(10_000)
_HUNDRED = Decimal(100)

RunFn = Callable[[Strategy, TaosConfig, BacktestData, BacktestOptions], BacktestResult]


class HarnessError(Exception):
    """Sweep atau walk-forward tidak bisa dijalankan dengan parameter ini."""


@dataclass(frozen=True)
class Objective:
    """Kriteria seleksi. Set dengan drawdown di atas batas tidak pernah terpilih."""

    name: ObjectiveName = "return"
    max_drawdown_pct: Decimal = DEFAULT_MAX_DRAWDOWN

    def __post_init__(self) -> None:
        if self.name not in get_args(ObjectiveName):
            choices = ", ".join(get_args(ObjectiveName))
            raise HarnessError(f"objective must be one of {choices}")
        if not (0 < self.max_drawdown_pct <= _HUNDRED):
            raise HarnessError("max drawdown must be between 0 and 100")


def parse_objective(name: str, max_drawdown_pct: Decimal) -> Objective:
    if name not in get_args(ObjectiveName):
        raise HarnessError(f"objective must be one of {', '.join(get_args(ObjectiveName))}")
    return Objective(cast("ObjectiveName", name), max_drawdown_pct)


def score(metrics: Metrics, objective: Objective) -> Decimal | None:
    """Skor seleksi; None berarti set ini tidak layak dipilih."""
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


def slice_data(data: BacktestData, end: datetime) -> BacktestData:
    """Hanya candle yang sudah tutup pada `end`: penjaga struktural terhadap lookahead."""
    candles = {
        key: tuple(c for c in series if _closes(c) <= end) for key, series in data.candles.items()
    }
    return BacktestData(candles, data.rules)


def _closes(candle: Candle) -> datetime:
    return candle.open_time + timeframe_delta(candle.timeframe)


# --- eksekusi ----------------------------------------------------------------------------------


def run_all(  # noqa: PLR0913 - satu batch run: data bersama, opsi, paralelisme
    variants: Sequence[Variant],
    config: TaosConfig,
    data: BacktestData,
    options: BacktestOptions,
    *,
    jobs: int = 1,
    run: RunFn = run_backtest,
) -> list[BacktestResult]:
    """Satu run per varian, urutan grid. `jobs > 1` memakai proses; urutan hasil tetap."""
    if not 1 <= jobs <= MAX_JOBS:
        raise HarnessError(f"--jobs must be between 1 and {MAX_JOBS}")
    tasks = [(v.strategy, config, data, options) for v in variants]
    if jobs == 1 or len(tasks) == 1 or run is not run_backtest:
        return [run(*task) for task in tasks]
    # spawn: proses anak bersih (tanpa thread/handle warisan); map mempertahankan urutan.
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=jobs, mp_context=context) as pool:
        return list(pool.map(_run_task, tasks))


def _run_task(task: tuple[Strategy, TaosConfig, BacktestData, BacktestOptions]) -> BacktestResult:
    return run_backtest(*task)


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
    results = run_all(variants, config, slice_data(data, options.end), options, jobs=jobs, run=run)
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
        rows=rows,
        best=best,
        skipped=skipped,
        warnings=tuple(_sweep_warnings(rows, best, objective, spec.decision_mode)),
    )


def _sweep_warnings(
    rows: Sequence[SweepRow], best: int | None, objective: Objective, mode: str
) -> list[str]:
    warnings = [
        "IN-SAMPLE: every set was chosen and scored on the same period; this table is not a"
        " performance estimate (use `taos backtest walkforward`)"
    ]
    warnings.extend(multiple_testing(len(rows)))
    if best is None:
        warnings.append(
            f"no parameter set met the objective (max drawdown <= {objective.max_drawdown_pct}%)"
        )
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


# --- jendela walk-forward ----------------------------------------------------------------------


@dataclass(frozen=True)
class WalkForwardPlan:
    train: timedelta
    test: timedelta
    step: timedelta | None = None  # default = test: periode test bersambung tanpa celah

    @property
    def stride(self) -> timedelta:
        return self.step if self.step is not None else self.test


def plan_windows(start: datetime, end: datetime, plan: WalkForwardPlan) -> tuple[Window, ...]:
    zero = timedelta(0)
    if plan.train <= zero or plan.test <= zero:
        raise HarnessError("--train and --test must be positive")
    if plan.stride < plan.test:
        # Periode test yang tumpang tindih tidak bisa dijahit menjadi satu kurva ekuitas.
        raise HarnessError("--step must be at least --test (test periods may not overlap)")
    windows: list[Window] = []
    cursor = start
    while cursor + plan.train + plan.test <= end:
        windows.append(Window(cursor, cursor + plan.train, cursor + plan.train + plan.test))
        cursor += plan.stride
    if not windows:
        raise HarnessError("period is too short for one --train + --test window")
    return tuple(windows)


def buy_and_hold_between(
    data: BacktestData, spec_key: tuple[tuple[str, ...], str], window: tuple[datetime, datetime],
    options: BacktestOptions,
) -> Decimal | None:  # fmt: skip
    """Baseline FR-EVAL-01 di periode yang sama: beli di open pertama, jual di close terakhir."""
    symbols, timeframe = spec_key
    start, end = window
    prices: list[tuple[Decimal, Decimal]] = []
    for symbol in symbols:
        bars = [
            c
            for c in data.candles.get((symbol, timeframe), ())
            if c.open_time >= start and _closes(c) <= end
        ]
        if bars:
            prices.append((bars[0].open, bars[-1].close))
    return buy_and_hold_pct(
        prices, fee_rate=options.fee_bps / _BPS, slippage=options.slippage_bps / _BPS
    )


def run_window(  # noqa: PLR0913, PLR0917 - satu jendela: seleksi di train, evaluasi di test
    index: int,
    window: Window,
    variants: Sequence[Variant],
    config: TaosConfig,
    data: BacktestData,
    options: BacktestOptions,
    objective: Objective,
    *,
    jobs: int = 1,
    run: RunFn = run_backtest,
) -> WindowResult:
    train = replace(options, start=window.train_start, end=window.train_end)
    # Seleksi hanya menerima candle yang tutup sebelum periode test dimulai.
    results = run_all(
        variants, config, slice_data(data, window.train_end), train, jobs=jobs, run=run
    )
    metrics = [r.metrics for r in results]
    best = select_best(metrics, objective)
    spec = variants[0].strategy.spec
    baseline = buy_and_hold_between(
        data, (spec.symbols, spec.timeframe), (window.train_end, window.test_end), options
    )
    eligible = sum(1 for m in metrics if score(m, objective) is not None)
    if best is None:
        return WindowResult(index, window, len(variants), eligible, None, None, None, baseline)
    test = replace(options, start=window.train_end, end=window.test_end)
    oos = run(variants[best].strategy, config, slice_data(data, window.test_end), test)
    return WindowResult(
        index, window, len(variants), eligible, variants[best].params, metrics[best], oos, baseline
    )


def stitch(
    windows: Sequence[WindowResult], allocation: Decimal
) -> tuple[list[EquityPoint], list[Decimal], Decimal]:
    """Kurva out-of-sample bersambung: setiap jendela diskalakan ke ekuitas akhir jendela
    sebelumnya (majemuk). PnL trade dan fee ikut diskalakan agar konsisten dengan kurvanya."""
    curve = [EquityPoint(windows[0].window.train_end, allocation)]
    pnls: list[Decimal] = []
    fees = Decimal(0)
    for result in windows:
        current = curve[-1].equity
        oos = result.out_of_sample
        if oos is None:  # tidak ada set yang layak: jendela ini tidak berdagang
            curve.append(EquityPoint(result.window.test_end, current))
            continue
        factor = current / oos.equity[0].equity
        curve.extend(EquityPoint(p.at, p.equity * factor) for p in oos.equity[1:])
        pnls.extend(t.pnl * factor for t in oos.trades if t.exit_reason != "open")
        fees += oos.metrics.fees * factor
    return curve, pnls, fees


def compound_pct(values: Sequence[Decimal | None]) -> Decimal | None:
    if not values or any(v is None for v in values):
        return None
    growth = Decimal(1)
    for value in values:
        growth *= 1 + (value or Decimal(0)) / _HUNDRED
    return (growth - 1) * _HUNDRED


def run_walkforward(  # noqa: PLR0913, PLR0917 - varian, data, periode, rencana, objektif, eksekusi
    variants: Sequence[Variant],
    config: TaosConfig,
    data: BacktestData,
    options: BacktestOptions,
    plan: WalkForwardPlan,
    objective: Objective,
    *,
    jobs: int = 1,
    run: RunFn = run_backtest,
    skipped: tuple[str, ...] = (),
) -> WalkForwardResult:
    windows = tuple(
        run_window(i, w, variants, config, data, options, objective, jobs=jobs, run=run)
        for i, w in enumerate(plan_windows(options.start, options.end, plan), start=1)
    )
    curve, pnls, fees = stitch(windows, config.equity_allocation)
    spec = variants[0].strategy.spec
    return WalkForwardResult(
        strategy=spec.name,
        decision_mode=spec.decision_mode,
        symbols=spec.symbols,
        options=options,
        objective=objective.name,
        max_drawdown_pct=objective.max_drawdown_pct,
        combinations=len(variants),
        windows=windows,
        out_of_sample=compute_metrics(curve, pnls, fees=fees),
        equity=tuple(curve),
        buy_and_hold_pct=compound_pct([w.buy_and_hold_pct for w in windows]),
        script_note=script_note(spec.decision_mode),
        skipped=skipped,
        warnings=tuple(_walkforward_warnings(windows, len(variants), plan)),
        notes=tuple(_notes(windows)),
    )


def _walkforward_warnings(
    windows: Sequence[WindowResult], combinations: int, plan: WalkForwardPlan
) -> list[str]:
    warnings: list[str] = []
    total = 0
    for w in windows:
        if w.out_of_sample is None:
            warnings.append(f"window {w.index}: no parameter set met the objective; stayed flat")
            continue
        trades = w.out_of_sample.metrics.trades
        total += trades
        if trades < MIN_TRADES:
            warnings.append(
                f"window {w.index}: {trades} out-of-sample trades, fewer than {MIN_TRADES}:"
                " too few to judge this window"
            )
    if total < MIN_TRADES:
        warnings.append(
            f"out-of-sample total: {total} trades, fewer than {MIN_TRADES}: the headline result"
            " is not statistically meaningful"
        )
    warnings.extend(multiple_testing(combinations))
    if plan.stride > plan.test:
        warnings.append("--step is longer than --test: out-of-sample periods have gaps")
    return warnings


def _notes(windows: Sequence[WindowResult]) -> list[str]:
    """Catatan mesin dari run out-of-sample, tanpa duplikat, urutan pertama muncul."""
    seen: dict[str, None] = {}
    for w in windows:
        if w.out_of_sample is not None:
            for note in w.out_of_sample.notes:
                seen.setdefault(note, None)
    return list(seen)
