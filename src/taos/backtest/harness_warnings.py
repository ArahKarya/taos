"""Peringatan laporan walk-forward (F8, B48): sampel kecil, jendela dilewati, overfit, holdout."""

from collections.abc import Sequence

from taos.backtest.grid import format_params
from taos.backtest.harness_coverage import INSUFFICIENT, SHORT_HISTORY
from taos.backtest.harness_diag import SPIKE_RATIO, changes, unstable
from taos.backtest.harness_results import HoldoutResult, WindowResult
from taos.backtest.harness_select import MIN_TRADES, Objective, multiple_testing

__all__ = ["holdout_warnings", "walk_warnings"]

_HUNDRED = 100


def walk_warnings(
    windows: Sequence[WindowResult],
    objective: Objective,
    combinations: int,
    *,
    gaps_between_tests: bool,
) -> list[str]:
    warnings = _window_warnings(windows, objective)
    warnings.extend(multiple_testing(combinations))
    if gaps_between_tests:
        warnings.append("--step is longer than --test: out-of-sample periods have gaps")
    warnings.extend(_coverage(windows))
    warnings.extend(_diagnostics(windows))
    return warnings


def _window_warnings(windows: Sequence[WindowResult], objective: Objective) -> list[str]:
    warnings: list[str] = []
    total = 0
    for w in windows:
        if w.skipped_reason is not None:
            warnings.append(f"window {w.index}: skipped ({w.skipped_reason}); counted as flat")
        elif w.out_of_sample is None:
            warnings.append(
                f"window {w.index}: no parameter set met the objective ({objective.describe()});"
                " stayed flat"
            )
        else:
            total += w.out_of_sample.metrics.trades
            warnings.extend(_window_sample(w))
    if total < MIN_TRADES:
        warnings.append(
            f"out-of-sample total: {total} trades, fewer than {MIN_TRADES}: the headline result"
            " is not statistically meaningful"
        )
    return warnings


def _window_sample(window: WindowResult) -> list[str]:
    trades = window.out_of_sample.metrics.trades if window.out_of_sample else 0
    if trades >= MIN_TRADES:
        return []
    return [
        f"window {window.index}: {trades} out-of-sample trades, fewer than {MIN_TRADES}:"
        " too few to judge this window"
    ]


def _coverage(windows: Sequence[WindowResult]) -> list[str]:
    short = [w for w in windows if (w.skipped_reason or "").startswith(INSUFFICIENT)]
    if not short:
        return []
    return [f"{len(short)} of {len(windows)} windows skipped: {SHORT_HISTORY}"]


def _diagnostics(windows: Sequence[WindowResult]) -> list[str]:
    warnings: list[str] = []
    for w in windows:
        robust = w.robustness
        if robust is not None and robust.lone_spike() and w.chosen is not None:
            warnings.append(
                f"window {w.index}: lone spike (diagnostic): {format_params(w.chosen)} scored"
                f" {robust.score} in-sample, but fewer than half of its"
                f" {len(robust.neighbours)} grid neighbours reach {SPIKE_RATIO * _HUNDRED}% of"
                " that; the choice is likely fitted to the train period"
            )
    changed, transitions = changes([w.chosen for w in windows if w.skipped_reason is None])
    if unstable(changed, transitions):
        warnings.append(
            f"chosen set changed in {changed} of {transitions} window transitions (diagnostic):"
            " more than half; the selection is unstable and likely chasing noise"
        )
    return warnings


def holdout_warnings(holdout: HoldoutResult | None) -> list[str]:
    if holdout is None:
        return []
    if holdout.result is None:
        return [f"holdout: not evaluated ({holdout.skipped_reason}); counted as flat"]
    trades = holdout.result.metrics.trades
    warnings = [
        "holdout: report it once; changing the grid, objective or periods after seeing it"
        " turns it into in-sample"
    ]
    if trades < MIN_TRADES:
        warnings.append(
            f"holdout: {trades} trades, fewer than {MIN_TRADES}: too few to judge the holdout"
        )
    return warnings
