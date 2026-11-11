"""Tampilan teks dan CSV harness backtest (F8, B48).

Walk-forward: baris pertama setelah judul selalu kinerja OUT-OF-SAMPLE. Angka in-sample hanya muncul
di blok DIAGNOSTIC yang berlabel, di bawah headline, agar tidak terbaca sebagai kinerja.
"""

import csv
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from taos.backtest.grid import format_params
from taos.backtest.harness_results import (
    CSV_HEADER,
    SweepResult,
    WalkForwardResult,
    WindowResult,
    csv_rows,
)

_MONEY = Decimal("0.01")
_TOP = 10


def render_sweep(result: SweepResult, quote: str) -> list[str]:
    o = result.options
    lines = [
        f"Sweep {result.strategy} · {_when(o.start)} → {_when(o.end)} · "
        f"{len(result.rows)} combinations · objective {result.objective}"
        f" (max drawdown <= {result.max_drawdown_pct}%, min {result.min_trades} trades)",
        "IN-SAMPLE table: chosen and scored on the same period — not a performance estimate",
    ]
    best = result.rows[result.best] if result.best is not None else None
    lines.append(f"best: {format_params(best.params)}" if best else "best: none eligible")
    for row in result.ranked()[:_TOP]:
        m = row.result.metrics
        rank = f"#{row.rank}" if row.rank is not None else "--"
        lines.append(
            f"  {rank:>4} {format_params(row.params)} · return {_pct(m.net_return_pct)}"
            f" · dd {_pct(m.max_drawdown_pct)} · Sharpe {_num(m.sharpe)}"
            f" · trades {m.trades} · expectancy {_num(m.expectancy)} {quote}"
        )
    if len(result.rows) > _TOP:
        lines.append(f"  ... {len(result.rows) - _TOP} more (use --csv or --json)")
    lines.extend(f"Skipped: {reason}" for reason in result.skipped)
    lines.extend(f"Warning: {w}" for w in result.warnings)
    return lines


def render_walkforward(result: WalkForwardResult, quote: str) -> list[str]:
    o = result.options
    m = result.out_of_sample
    lines = [
        f"Walk-forward {result.strategy} · {', '.join(result.symbols)} · "
        f"{_when(o.start)} → {_when(o.end)} · {len(result.windows)} windows · "
        f"{result.combinations} combinations · objective {result.objective}"
        f" (max drawdown <= {result.max_drawdown_pct}%, min {result.min_trades} train trades)",
        f"OUT-OF-SAMPLE return {_pct(m.net_return_pct)} · max drawdown"
        f" {_pct(m.max_drawdown_pct)} · Sharpe {_num(m.sharpe)} · trades {m.trades}"
        f" · expectancy {_num(m.expectancy)} {quote}/trade",
        f"  vs buy & hold on the same periods: {_pct(result.buy_and_hold_pct)} · equity"
        f" {_q(m.start_equity)} → {_q(m.end_equity)} {quote} · fees {_q(m.fees)} {quote}",
        f"  {result.script_note}",
        "Windows (test period, chosen on the preceding train period only):",
    ]
    lines.extend(_window_line(w) for w in result.windows)
    lines.append("DIAGNOSTIC — in-sample vs out-of-sample (not performance):")
    lines.extend(_diagnostic_line(w) for w in result.windows)
    lines.extend(f"Skipped: {reason}" for reason in result.skipped)
    lines.extend(f"Warning: {w}" for w in result.warnings)
    lines.extend(f"Note: {note}" for note in result.notes)
    return lines


def _window_line(w: WindowResult) -> str:
    span = f"{_when(w.window.train_end)} → {_when(w.window.test_end)}"
    if w.skipped_reason is not None:
        return f"  {w.index}. {span} · skipped: {w.skipped_reason}"
    if w.chosen is None or w.out_of_sample is None:
        return f"  {w.index}. {span} · flat (no set met the objective, {w.eligible} eligible)"
    m = w.out_of_sample.metrics
    return (
        f"  {w.index}. {span} · {format_params(w.chosen)} · OOS {_pct(m.net_return_pct)}"
        f" · trades {m.trades} ({w.window_end_closes} closed at window end)"
        f" · buy & hold {_pct(w.buy_and_hold_pct)}"
    )


def _diagnostic_line(w: WindowResult) -> str:
    in_sample = w.in_sample.net_return_pct if w.in_sample else None
    return (
        f"  {w.index}. in-sample {_pct(in_sample)} ({_pct(w.in_sample_per_day())}/day)"
        f" vs out-of-sample {_pct(w.out_of_sample_per_day())}/day"
    )


def write_csv(path: Path, result: SweepResult) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADER)
        writer.writerows(csv_rows(result))


def _when(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


def _q(value: Decimal) -> str:
    return format(value.quantize(_MONEY), "f")


def _num(value: Decimal | None) -> str:
    return "n/a" if value is None else format(value.quantize(_MONEY), "f")


def _pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value.quantize(_MONEY)}%"
