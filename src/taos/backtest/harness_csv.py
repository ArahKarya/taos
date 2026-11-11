"""`--csv` walk-forward (F8, B48): satu baris per jendela, lalu satu baris holdout bila ada.

Kolom `train_*` adalah angka in-sample set terpilih (diagnostik, diberi awalan agar tidak tertukar);
kolom `test_*` adalah out-of-sample. Decimal ditulis sebagai string biasa tanpa notasi ilmiah.
"""

import csv
from datetime import datetime
from pathlib import Path

from taos.backtest.grid import ParamSet, format_params
from taos.backtest.harness_diag import changes
from taos.backtest.harness_results import (
    HoldoutResult,
    WalkForwardResult,
    WindowResult,
    csv_cell,
)
from taos.backtest.harness_select import MIN_TRADES
from taos.backtest.results import WINDOW_END, BacktestResult

__all__ = ["WALKFORWARD_CSV_HEADER", "walkforward_csv_rows", "write_walkforward_csv"]

WALKFORWARD_CSV_HEADER: tuple[str, ...] = (
    "kind", "window", "train_start", "train_end", "test_start", "test_end", "status", "chosen",
    "candidates", "eligible", "train_return_pct", "train_max_drawdown_pct", "train_trades",
    "train_rank", "test_return_pct", "test_max_drawdown_pct", "test_sharpe", "test_trades",
    "test_win_rate_pct", "test_fees", "test_end_equity", "window_end_closes", "buy_and_hold_pct",
    "in_sample_per_day_pct", "out_of_sample_per_day_pct", "return_per_day_ratio", "flags",
    "skipped_reason",
)  # fmt: skip


def write_walkforward_csv(path: Path, result: WalkForwardResult) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(WALKFORWARD_CSV_HEADER)
        writer.writerows(walkforward_csv_rows(result))


def walkforward_csv_rows(result: WalkForwardResult) -> list[list[str]]:
    rows: list[list[str]] = []
    previous: ParamSet | None = None
    for window in result.windows:
        rows.append(_window_row(window, previous))
        previous = window.chosen if window.chosen is not None else previous
    if result.holdout is not None:
        rows.append(_holdout_row(result.holdout))
    return rows


def _window_row(w: WindowResult, previous: ParamSet | None) -> list[str]:
    train = w.in_sample
    robust = w.robustness
    values = (
        "window", w.index, _at(w.window.train_start), _at(w.window.train_end),
        _at(w.window.train_end), _at(w.window.test_end), _status(w), _chosen(w.chosen),
        w.candidates, w.eligible, train and train.net_return_pct,
        train and train.max_drawdown_pct, train and train.trades, robust and robust.rank,
        *_test_cells(w.out_of_sample), w.window_end_closes, w.buy_and_hold_pct,
        w.in_sample_per_day(), w.out_of_sample_per_day(), w.degradation(),
        ";".join(_flags(w, previous)), w.skipped_reason,
    )  # fmt: skip
    return [csv_cell(v) for v in values]


def _holdout_row(h: HoldoutResult) -> list[str]:
    status = "skipped" if h.result is None else "ok"
    values = (
        "holdout", h.source_window, None, None, _at(h.start), _at(h.end), status,
        _chosen(h.chosen), None, None, None, None, None, None, *_test_cells(h.result),
        _closes(h.result), h.buy_and_hold_pct, None, None, None,
        ";".join(_sample_flags(h.result, skipped=h.result is None)), h.skipped_reason,
    )  # fmt: skip
    return [csv_cell(v) for v in values]


def _test_cells(result: BacktestResult | None) -> tuple[object, ...]:
    if result is None:
        return (None,) * 7
    m = result.metrics
    return (
        m.net_return_pct, m.max_drawdown_pct, m.sharpe, m.trades, m.win_rate_pct, m.fees,
        m.end_equity,
    )  # fmt: skip


def _status(w: WindowResult) -> str:
    if w.skipped_reason is not None:
        return "skipped"
    return "flat" if w.out_of_sample is None else "ok"


def _flags(w: WindowResult, previous: ParamSet | None) -> list[str]:
    flags = _sample_flags(w.out_of_sample, skipped=w.skipped_reason is not None)
    if w.skipped_reason is None and w.out_of_sample is None:
        flags.append("flat")
    if w.robustness is not None and w.robustness.lone_spike():
        flags.append("lone_spike")
    if w.chosen is not None and previous is not None and changes([previous, w.chosen])[0]:
        flags.append("set_changed")
    return flags


def _sample_flags(result: BacktestResult | None, *, skipped: bool) -> list[str]:
    if skipped:
        return ["skipped"]
    if result is not None and result.metrics.trades < MIN_TRADES:
        return ["few_trades"]
    return []


def _closes(result: BacktestResult | None) -> int:
    return sum(1 for t in (result.trades if result else ()) if t.exit_reason == WINDOW_END)


def _chosen(params: ParamSet | None) -> str | None:
    return None if params is None else format_params(params)


def _at(value: datetime) -> str:
    return value.isoformat()
