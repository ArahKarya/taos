"""Edge vs acak + percobaan untuk `taos backtest run|sweep|walkforward` (Q1 §2, B64).

Urutan di setiap perintah: run berhasil → susun `TrialPlan` → hitung percobaan TERMASUK yang ini
(read-only) → nilai signifikansi → catat percobaan (kecuali `--no-record`) → baru keluarkan hasil.
Gagal mencatat = perintah gagal: percobaan yang hilang membuat koreksi p terlalu longgar.

- run: trade tertutup periode itu; `grid_key` kosong, kecuali `--timeframe` (hipotesis lain).
- walkforward: HANYA trade out-of-sample jendela-jendela yang dijahit (holdout tidak ikut, ia
  dilaporkan sekali terpisah), harga dari awal test pertama sampai akhir test terakhir.
- sweep: dicatat, tanpa nilai (seleksi in-sample membuat p tak bermakna).
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

from taos.backtest.edge import EdgeOptions, Kind, TrialPlan, evaluate, price_series, sig_trades
from taos.backtest.engine import BacktestError
from taos.backtest.harness_results import WalkForwardResult
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult, Trade
from taos.backtest.trial_log import record, trials_including
from taos.config.profile import ProfilePaths
from taos.eval.significance import Significance
from taos.eval.trials import grid_key, spec_sha
from taos.skills.loader import Strategy

__all__ = ["assess_run", "assess_walkforward", "plan_for", "record_plan"]

type Period = tuple[datetime, datetime]


def plan_for(
    strategy: Strategy,
    *,
    kind: Kind,
    grid: Mapping[str, Sequence[str]],
    configs: int,
    period: Period,
) -> TrialPlan:
    try:
        # Teks SKILL.md yang benar-benar diuji (juga folder `--skills-dir` milik job web).
        text = strategy.path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BacktestError(f"cannot read {strategy.path.name}: {exc}") from None
    return TrialPlan(strategy.spec.name, spec_sha(text), grid_key(grid), max(1, configs), kind,
                     f"{period[0].isoformat()}/{period[1].isoformat()}")  # fmt: skip


def record_plan(
    paths: ProfilePaths, plan: TrialPlan, edge: EdgeOptions, now: Callable[[], datetime]
) -> None:
    if edge.record:
        record(paths, plan, now=now())


def _assess(  # noqa: PLR0913 - trade, data, strategi, periode, percobaan, opsi
    paths: ProfilePaths,
    trades: Sequence[Trade],
    data: BacktestData,
    strategy: Strategy,
    *,
    period: Period,
    options: BacktestOptions,
    plan: TrialPlan,
    edge: EdgeOptions,
) -> Significance:
    spec = strategy.spec
    return evaluate(
        sig_trades(trades, fee_bps=options.fee_bps, slippage_bps=options.slippage_bps),
        price_series(data, spec.symbols, spec.timeframe, period),
        version=spec.version, period=period, plan=plan,
        trials=trials_including(paths, plan), options=edge,
    )  # fmt: skip


def assess_run(  # noqa: PLR0913 - hasil, data, strategi, override, opsi
    paths: ProfilePaths,
    strategy: Strategy,
    result: BacktestResult,
    data: BacktestData,
    *,
    timeframe: str | None,
    edge: EdgeOptions,
) -> tuple[Significance, TrialPlan]:
    period = (result.options.start, result.options.end)
    grid = {"timeframe": [timeframe]} if timeframe is not None else {}
    plan = plan_for(strategy, kind="run", grid=grid, configs=1, period=period)
    sig = _assess(paths, result.trades, data, strategy, period=period, options=result.options,
                  plan=plan, edge=edge)  # fmt: skip
    return sig, plan


def assess_walkforward(  # noqa: PLR0913 - hasil, data, strategi dasar, grid, opsi
    paths: ProfilePaths,
    strategy: Strategy,
    result: WalkForwardResult,
    data: BacktestData,
    *,
    grid: Mapping[str, Sequence[str]],
    edge: EdgeOptions,
) -> tuple[Significance, TrialPlan]:
    plan = plan_for(strategy, kind="walkforward", grid=grid, configs=result.combinations,
                    period=(result.options.start, result.options.end))  # fmt: skip
    period = (result.windows[0].window.train_end, result.windows[-1].window.test_end)
    oos = [t for w in result.windows if w.out_of_sample for t in w.out_of_sample.trades]
    sig = _assess(paths, oos, data, strategy, period=period, options=result.options, plan=plan,
                  edge=edge)  # fmt: skip
    return sig, plan
