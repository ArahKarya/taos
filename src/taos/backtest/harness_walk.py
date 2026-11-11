"""Walk-forward (F8, B48): pilih di train, uji di test berikutnya, jahit kurva out-of-sample.

Untuk setiap jendela, set parameter dipilih HANYA dari periode train (data dipotong di akhir train),
lalu dijalankan di periode test. Semua run menutup posisi yang masih terbuka di akhir periodenya
dengan fee dan slippage (`close_at_end`). Kinerja yang dilaporkan hanya kurva test yang dijahit;
Sharpe-nya dihitung di grid harian penuh, jadi hari tanpa perdagangan (jendela flat, celah) ikut
menurunkan rata-rata return seperti yang dialami modal.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from taos.backtest.engine import BacktestError, run_backtest
from taos.backtest.grid import Variant
from taos.backtest.harness_coverage import insufficient, period_gaps
from taos.backtest.harness_diag import robustness
from taos.backtest.harness_exec import RunFn, Runner, closes_at, slice_data
from taos.backtest.harness_holdout import holdout_start, run_holdout
from taos.backtest.harness_results import HoldoutResult, WalkForwardResult, Window, WindowResult
from taos.backtest.harness_select import HarnessError, Objective, score, script_note, select_best
from taos.backtest.harness_warnings import holdout_warnings, walk_warnings
from taos.backtest.results import BacktestData, BacktestOptions
from taos.config.schema import TaosConfig
from taos.eval.metrics import (
    EquityPoint,
    Metrics,
    buy_and_hold_pct,
    compute_metrics,
    filled_daily_returns,
    sharpe_ratio,
)
from taos.skills.schema import StrategySpec

__all__ = [
    "WalkForwardPlan",
    "compound_pct",
    "oos_metrics",
    "plan_windows",
    "run_walkforward",
    "stitch",
    "window_gaps",
]

_BPS = Decimal(10_000)
_HUNDRED = Decimal(100)
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class WalkForwardPlan:
    train: timedelta
    test: timedelta
    step: timedelta | None = None  # default = test: periode test bersambung tanpa celah
    holdout: timedelta | None = None  # periode akhir yang disisihkan, dinilai sekali di akhir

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
        series = data.candles.get((symbol, timeframe), ())
        bars = [c for c in series if c.open_time >= start and closes_at(c) <= end]
        if bars:
            prices.append((bars[0].open, bars[-1].close))
    return buy_and_hold_pct(
        prices, fee_rate=options.fee_bps / _BPS, slippage=options.slippage_bps / _BPS
    )


def run_window(  # noqa: PLR0913 - satu jendela: seleksi di train, evaluasi di test
    index: int,
    window: Window,
    variants: Sequence[Variant],
    config: TaosConfig,
    options: BacktestOptions,
    *,
    objective: Objective,
    runner: Runner,
    baseline: Decimal | None,
    gaps: Sequence[str] = (),
) -> WindowResult:
    size = len(variants)
    if gaps:  # riwayat bursa tidak menutup jendela ini: hasilnya akan menyesatkan
        return WindowResult(index, window, size, 0, None, None, None, None, insufficient(gaps))
    train = replace(options, start=window.train_start, end=window.train_end)
    try:
        # Runner memotong data di akhir train: seleksi tidak pernah melihat candle test.
        results = runner.batch([v.strategy for v in variants], config, train)
    except BacktestError as exc:  # jendela tanpa candle: lewati, jangan gagalkan semuanya
        return WindowResult(index, window, size, 0, None, None, None, None, str(exc))
    metrics = [r.metrics for r in results]
    scores = [score(m, objective) for m in metrics]
    best = select_best(metrics, objective)
    eligible = sum(1 for s in scores if s is not None)
    if best is None:
        return WindowResult(index, window, size, eligible, None, None, None, baseline)
    test = replace(options, start=window.train_end, end=window.test_end)
    try:
        [oos] = runner.batch([variants[best].strategy], config, test)
    except BacktestError as exc:
        return WindowResult(index, window, size, eligible, None, None, None, None, str(exc))
    return WindowResult(
        index, window, size, eligible, variants[best].params, metrics[best], oos, baseline,
        robustness=robustness(best, variants, scores),
    )  # fmt: skip


def window_gaps(data: BacktestData, spec: StrategySpec, window: Window) -> list[str]:
    """Alasan cakupan untuk train dan test; kosong = riwayat cukup untuk jendela ini."""
    periods = ((window.train_start, window.train_end), (window.train_end, window.test_end))
    gaps = [g for p in periods for g in period_gaps(data, spec.symbols, spec.timeframe, p)]
    return list(dict.fromkeys(gaps))


def stitch(
    windows: Sequence[WindowResult], allocation: Decimal
) -> tuple[list[EquityPoint], list[Decimal], Decimal]:
    """Kurva out-of-sample bersambung: setiap jendela diskalakan ke ekuitas akhir jendela
    sebelumnya (majemuk). PnL trade dan fee ikut diskalakan agar konsisten dengan kurvanya.
    Jendela yang tidak berdagang tetap mendapat titik harian dengan ekuitas yang sama."""
    curve = [EquityPoint(windows[0].window.train_end, allocation)]
    pnls: list[Decimal] = []
    fees = Decimal(0)
    for result in windows:
        current = curve[-1].equity
        oos = result.out_of_sample
        if oos is None:
            curve.extend(_flat(result.window.train_end, result.window.test_end, current))
            continue
        factor = current / oos.equity[0].equity
        curve.extend(EquityPoint(p.at, p.equity * factor) for p in oos.equity[1:])
        pnls.extend(t.pnl * factor for t in oos.trades if t.exit_reason != "open")
        fees += oos.metrics.fees * factor
    return curve, pnls, fees


def _flat(start: datetime, end: datetime, equity: Decimal) -> list[EquityPoint]:
    points: list[EquityPoint] = []
    moment = start + _DAY
    while moment < end:
        points.append(EquityPoint(moment, equity))
        moment += _DAY
    return [*points, EquityPoint(end, equity)]


def oos_metrics(curve: Sequence[EquityPoint], pnls: Sequence[Decimal], fees: Decimal) -> Metrics:
    """Metrik headline; Sharpe dari grid harian penuh (hari tanpa titik = return nol)."""
    metrics = compute_metrics(curve, pnls, fees=fees)
    return replace(metrics, sharpe=sharpe_ratio(filled_daily_returns(curve)))


def compound_pct(values: Sequence[Decimal | None]) -> Decimal | None:
    """Return majemuk; jendela tanpa data (None) dilewati."""
    known = [v for v in values if v is not None]
    if not known:
        return None
    growth = Decimal(1)
    for value in known:
        growth *= 1 + value / _HUNDRED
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
    spec = variants[0].strategy.spec
    cut = holdout_start(options, plan.holdout)
    # Penjaga struktural: tanpa candle holdout di data jendela, tidak ada seleksi yang bisa
    # melihatnya, apa pun periode yang diminta run.
    selection = slice_data(data, cut) if plan.holdout else data
    windows = _run_windows(
        variants, config, selection, replace(options, end=cut), plan, objective,
        jobs=jobs, run=run,
    )  # fmt: skip
    holdout = _holdout(windows[-1], variants, config, data, replace(options, start=cut), run)
    curve, pnls, fees = stitch(windows, config.equity_allocation)
    warnings = walk_warnings(
        windows, objective, len(variants), gaps_between_tests=plan.stride > plan.test
    )
    return WalkForwardResult(
        strategy=spec.name,
        decision_mode=spec.decision_mode,
        symbols=spec.symbols,
        options=options,
        objective=objective.name,
        max_drawdown_pct=objective.max_drawdown_pct,
        min_trades=objective.min_trades,
        combinations=len(variants),
        windows=windows,
        out_of_sample=oos_metrics(curve, pnls, fees),
        equity=tuple(curve),
        buy_and_hold_pct=compound_pct([w.buy_and_hold_pct for w in windows]),
        script_note=script_note(spec.decision_mode),
        skipped=skipped,
        warnings=(*warnings, *holdout_warnings(holdout)),
        notes=tuple(_notes(windows)),
        holdout=holdout,
    )


def _run_windows(  # noqa: PLR0913, PLR0917 - varian, data, periode, rencana, objektif, eksekusi
    variants: Sequence[Variant],
    config: TaosConfig,
    data: BacktestData,
    options: BacktestOptions,
    plan: WalkForwardPlan,
    objective: Objective,
    *,
    jobs: int,
    run: RunFn,
) -> tuple[WindowResult, ...]:
    """Semua jendela atas `options` (akhir = awal holdout), satu pool untuk semuanya."""
    closing = replace(options, close_at_end=True)
    spec = variants[0].strategy.spec
    key = (spec.symbols, spec.timeframe)
    with Runner(data, jobs=jobs, run=run) as runner:
        return tuple(
            run_window(
                i, w, variants, config, closing, objective=objective, runner=runner,
                baseline=buy_and_hold_between(data, key, (w.train_end, w.test_end), options),
                gaps=window_gaps(data, spec, w),
            )
            for i, w in enumerate(plan_windows(options.start, options.end, plan), start=1)
        )  # fmt: skip


def _holdout(  # noqa: PLR0913, PLR0917 - jendela terakhir dan periode holdout
    last: WindowResult,
    variants: Sequence[Variant],
    config: TaosConfig,
    data: BacktestData,
    options: BacktestOptions,
    run: RunFn,
) -> HoldoutResult | None:
    if options.start >= options.end:
        return None  # tanpa --holdout: awal holdout = akhir periode
    spec = variants[0].strategy.spec
    baseline = buy_and_hold_between(
        data, (spec.symbols, spec.timeframe), (options.start, options.end), options
    )
    closing = replace(options, close_at_end=True)
    return run_holdout(last, variants, config, data, closing, run=run, baseline=baseline)


def _notes(windows: Sequence[WindowResult]) -> list[str]:
    """Catatan mesin dari run out-of-sample, tanpa duplikat, urutan pertama muncul."""
    seen: dict[str, None] = {}
    for w in windows:
        if w.out_of_sample is not None:
            for note in w.out_of_sample.notes:
                seen.setdefault(note, None)
    return list(seen)
