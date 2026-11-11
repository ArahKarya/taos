"""Holdout akhir walk-forward (F8, B48): periode terakhir yang tidak pernah disentuh seleksi.

`--holdout 30d` memotong 30 hari terakhir dari periode SEBELUM jendela direncanakan; data untuk
semua jendela dipotong di awal holdout, jadi tidak ada run seleksi maupun test yang menerima candle
holdout. Setelah semua jendela selesai, holdout dijalankan sekali dengan set yang dipilih jendela
train terakhir.

Kenapa set jendela terakhir, bukan set yang paling sering terpilih: set jendela terakhir adalah yang
akan dipasang operator saat itu (dipilih dari data paling baru, dengan aturan yang sama seperti
setiap jendela), jadi holdout menilai prosedur walk-forward apa adanya. Set paling sering terpilih
adalah agregat lintas jendela yang tidak pernah diuji sebagai satu keputusan, dan seri-nya butuh
aturan tambahan. Bila jendela terakhir tidak memilih apa pun (flat atau dilewati), holdout juga
flat: tidak ada keputusan untuk diuji.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from taos.backtest.engine import BacktestError, run_backtest
from taos.backtest.grid import Variant
from taos.backtest.harness_coverage import insufficient, period_gaps
from taos.backtest.harness_exec import RunFn, Runner
from taos.backtest.harness_results import HoldoutResult, WindowResult
from taos.backtest.harness_select import HarnessError
from taos.backtest.results import BacktestData, BacktestOptions
from taos.config.schema import TaosConfig

__all__ = ["holdout_start", "run_holdout"]


def holdout_start(options: BacktestOptions, holdout: timedelta | None) -> datetime:
    """Akhir periode yang boleh dipakai jendela; = akhir periode bila tanpa holdout."""
    if holdout is None:
        return options.end
    if holdout <= timedelta(0):
        raise HarnessError("--holdout must be positive")
    return options.end - holdout


def run_holdout(  # noqa: PLR0913 - jendela terakhir, varian, data, periode, eksekusi, baseline
    last: WindowResult,
    variants: Sequence[Variant],
    config: TaosConfig,
    data: BacktestData,
    options: BacktestOptions,
    *,
    run: RunFn = run_backtest,
    baseline: Decimal | None = None,
) -> HoldoutResult:
    """`options` = periode holdout (awal holdout sampai akhir periode), sudah `close_at_end`."""
    flat = HoldoutResult(options.start, options.end, last.index, last.chosen, None, baseline)
    spec = variants[0].strategy.spec
    gaps = period_gaps(data, spec.symbols, spec.timeframe, (options.start, options.end))
    if gaps:
        return replace(flat, skipped_reason=insufficient(gaps))
    if last.chosen is None:
        why = "was skipped" if last.skipped_reason else "had no eligible parameter set"
        return replace(flat, skipped_reason=f"window {last.index} {why}; holdout stays flat")
    strategy = next(v.strategy for v in variants if v.params == last.chosen)
    try:
        with Runner(data, run=run) as runner:
            [result] = runner.batch([strategy], config, options)
    except BacktestError as exc:
        return replace(flat, skipped_reason=str(exc))
    return replace(flat, result=result)
