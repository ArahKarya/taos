"""Hasil harness backtest (F8, B48): tabel sweep dan walk-forward, beserta bentuk JSON/CSV-nya.

Kinerja walk-forward hanya diambil dari periode out-of-sample. Angka in-sample tetap dibawa, tetapi
hanya di bagian `diagnostic` dan selalu diberi label, agar tidak terbaca sebagai kinerja (B48).
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from taos.backtest.grid import ParamSet, format_params
from taos.backtest.harness_diag import SPIKE_RATIO, Robustness, changes
from taos.backtest.results import (
    WINDOW_END,
    BacktestOptions,
    BacktestResult,
    decimal_str,
    metrics_dict,
)
from taos.eval.metrics import EquityPoint, Metrics

ObjectiveName = Literal["return", "sharpe", "expectancy"]
EXPLICIT_FEE = "--fee-bps"  # asal fee: diberikan operator (lawan: bawaan venue, `fees.py`)
_DAY_SECONDS = Decimal(86_400)


@dataclass(frozen=True)
class SweepRow:
    params: ParamSet
    result: BacktestResult
    score: Decimal | None  # None = tidak memenuhi objektif (drawdown terlalu besar, metrik n/a)
    rank: int | None = None


@dataclass(frozen=True)
class SweepResult:
    strategy: str
    decision_mode: str
    options: BacktestOptions
    objective: ObjectiveName
    max_drawdown_pct: Decimal
    min_trades: int
    rows: tuple[SweepRow, ...]  # urutan grid
    best: int | None
    skipped: tuple[str, ...]
    warnings: tuple[str, ...]
    fee_source: str = EXPLICIT_FEE

    def ranked(self) -> tuple[SweepRow, ...]:
        """Baris layak urut skor menurun (seri: urutan grid), lalu baris yang tidak layak."""
        eligible = sorted(
            (i for i, r in enumerate(self.rows) if r.score is not None),
            key=lambda i: (-(self.rows[i].score or Decimal(0)), i),
        )
        rest = [r for r in self.rows if r.score is None]
        ranked = [_with_rank(self.rows[i], n) for n, i in enumerate(eligible, start=1)]
        return (*ranked, *rest)

    def to_dict(self) -> dict[str, object]:
        best = self.rows[self.best] if self.best is not None else None
        return {
            "kind": "sweep",
            "in_sample": True,  # sweep menilai satu periode yang sama dengan seleksinya
            "strategy": self.strategy,
            "decision_mode": self.decision_mode,
            "from": self.options.start.isoformat(),
            "to": self.options.end.isoformat(),
            **_costs(self.options, self.fee_source),
            "objective": self.objective,
            "max_drawdown_pct": decimal_str(self.max_drawdown_pct),
            "min_trades": self.min_trades,
            "combinations": len(self.rows),
            "skipped": list(self.skipped),
            "best": None if best is None else _params(best.params),
            "rows": [_row_dict(r) for r in self.ranked()],
            "warnings": list(self.warnings),
        }


def _costs(options: BacktestOptions, fee_source: str) -> dict[str, object]:
    return {
        "fee_bps": decimal_str(options.fee_bps),
        "fee_source": fee_source,
        "slippage_bps": decimal_str(options.slippage_bps),
    }


def _with_rank(row: SweepRow, rank: int) -> SweepRow:
    return SweepRow(row.params, row.result, row.score, rank)


def _params(params: ParamSet) -> dict[str, str]:
    return dict(params)


def _row_dict(row: SweepRow) -> dict[str, object]:
    return {
        "rank": row.rank,
        "params": _params(row.params),
        "eligible": row.score is not None,
        "score": decimal_str(row.score),
        "metrics": metrics_dict(row.result.metrics),
        "buy_and_hold_pct": decimal_str(row.result.buy_and_hold_pct),
    }


CSV_HEADER = (
    "rank", "params", "eligible", "score", "net_return_pct", "max_drawdown_pct", "sharpe",
    "expectancy", "trades", "win_rate_pct", "fees", "end_equity", "buy_and_hold_pct",
)  # fmt: skip


def csv_rows(result: SweepResult) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in result.ranked():
        m = row.result.metrics
        values = (
            row.rank, format_params(row.params), row.score is not None, row.score,
            m.net_return_pct, m.max_drawdown_pct, m.sharpe, m.expectancy, m.trades,
            m.win_rate_pct, m.fees, m.end_equity, row.result.buy_and_hold_pct,
        )  # fmt: skip
        rows.append([csv_cell(v) for v in values])
    return rows


def csv_cell(value: object) -> str:
    """Sel CSV: kosong untuk None, Decimal tanpa notasi ilmiah, bool huruf kecil."""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value).lower() if isinstance(value, bool) else str(value)


@dataclass(frozen=True)
class Window:
    train_start: datetime
    train_end: datetime  # = awal test
    test_end: datetime


@dataclass(frozen=True)
class WindowResult:
    index: int
    window: Window
    candidates: int
    eligible: int
    chosen: ParamSet | None  # None: tidak ada set yang memenuhi objektif; jendela ini flat
    in_sample: Metrics | None  # DIAGNOSTIK: metrik set terpilih di periode train
    out_of_sample: BacktestResult | None
    buy_and_hold_pct: Decimal | None  # baseline di periode test yang sama
    skipped_reason: str | None = None  # jendela tanpa candle: dilewati, dihitung flat
    robustness: Robustness | None = None  # DIAGNOSTIK: peringkat set terpilih dan tetangganya

    @property
    def window_end_closes(self) -> int:
        """Posisi yang ditutup paksa di akhir periode test (fee dan slippage dibayar)."""
        trades = self.out_of_sample.trades if self.out_of_sample else ()
        return sum(1 for t in trades if t.exit_reason == WINDOW_END)

    def in_sample_per_day(self) -> Decimal | None:
        w = self.window
        return _per_day(self.in_sample, w.train_start, w.train_end)

    def out_of_sample_per_day(self) -> Decimal | None:
        oos = self.out_of_sample.metrics if self.out_of_sample else None
        return _per_day(oos, self.window.train_end, self.window.test_end)

    def degradation(self) -> Decimal | None:
        """Return per hari out-of-sample / in-sample. 1 = tanpa penurunan; mendekati 0 atau
        negatif = keunggulan train tidak terbawa. None bila train tidak untung (rasio tak
        bermakna) atau jendela tidak berdagang."""
        in_sample, oos = self.in_sample_per_day(), self.out_of_sample_per_day()
        if in_sample is None or oos is None or in_sample <= 0:
            return None
        return oos / in_sample

    def diagnostic(self) -> dict[str, object]:
        robust = self.robustness
        return {
            "label": "in-sample vs out-of-sample (diagnostic, not performance)",
            "in_sample_return_pct": decimal_str(self.in_sample and self.in_sample.net_return_pct),
            "in_sample_return_per_day_pct": decimal_str(self.in_sample_per_day()),
            "out_of_sample_return_per_day_pct": decimal_str(self.out_of_sample_per_day()),
            "return_per_day_ratio": decimal_str(self.degradation()),
            "in_sample_trades": self.in_sample.trades if self.in_sample else None,
            "chosen_rank": robust.rank if robust else None,
            "chosen_score": decimal_str(robust.score) if robust else None,
            "neighbours": [
                {"params": _params(n.params), "rank": n.rank, "score": decimal_str(n.score)}
                for n in (robust.neighbours if robust else ())
            ],
            "lone_spike": robust.lone_spike() if robust else False,
        }

    def to_dict(self) -> dict[str, object]:
        w = self.window
        oos = self.out_of_sample
        return {
            "window": self.index,
            "train": [w.train_start.isoformat(), w.train_end.isoformat()],
            "test": [w.train_end.isoformat(), w.test_end.isoformat()],
            "candidates": self.candidates,
            "eligible": self.eligible,
            "chosen": None if self.chosen is None else _params(self.chosen),
            "skipped_reason": self.skipped_reason,
            "window_end_closes": self.window_end_closes,
            "out_of_sample": None if oos is None else metrics_dict(oos.metrics),
            "buy_and_hold_pct": decimal_str(self.buy_and_hold_pct),
            "diagnostic": self.diagnostic(),
        }


def _per_day(metrics: Metrics | None, start: datetime, end: datetime) -> Decimal | None:
    """Return per hari: train dan test berbeda panjang, jadi return mentahnya tidak sebanding."""
    if metrics is None:
        return None
    days = Decimal(int((end - start).total_seconds())) / _DAY_SECONDS
    return metrics.net_return_pct / days if days > 0 else None


@dataclass(frozen=True)
class WalkForwardResult:
    strategy: str
    decision_mode: str
    symbols: tuple[str, ...]
    options: BacktestOptions
    objective: ObjectiveName
    max_drawdown_pct: Decimal
    min_trades: int
    combinations: int
    windows: tuple[WindowResult, ...]
    out_of_sample: Metrics  # HEADLINE: hanya periode test yang dijahit
    equity: tuple[EquityPoint, ...]
    buy_and_hold_pct: Decimal | None
    script_note: str
    skipped: tuple[str, ...]
    warnings: tuple[str, ...]
    notes: tuple[str, ...]
    holdout: "HoldoutResult | None" = None  # periode akhir yang tidak pernah dipakai seleksi
    fee_source: str = EXPLICIT_FEE

    def stability(self) -> tuple[int, int]:
        """(pergantian set terpilih, transisi antar-jendela yang dibandingkan)."""
        return changes([w.chosen for w in self.windows if w.skipped_reason is None])

    def diagnostics(self) -> dict[str, object]:
        changed, transitions = self.stability()
        return {
            "label": "diagnostic, not performance",
            "chosen_set_changes": changed,
            "window_transitions": transitions,
            "lone_spike_windows": [
                w.index for w in self.windows if w.robustness and w.robustness.lone_spike()
            ],
            "spike_ratio": decimal_str(SPIKE_RATIO),
        }

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": "walkforward",
            "strategy": self.strategy,
            "decision_mode": self.decision_mode,
            "symbols": list(self.symbols),
            "from": self.options.start.isoformat(),
            "to": self.options.end.isoformat(),
            **_costs(self.options, self.fee_source),
            "objective": self.objective,
            "max_drawdown_pct": decimal_str(self.max_drawdown_pct),
            "min_trades": self.min_trades,
            "combinations": self.combinations,
            "out_of_sample": metrics_dict(self.out_of_sample),
            "baselines": {
                "buy_and_hold_pct": decimal_str(self.buy_and_hold_pct),
                "buy_and_hold_basis": "same out-of-sample periods, compounded, equal weight",
                "script_version": {"evaluated": True, "note": self.script_note},
            },
            "equity": [
                {"at": p.at.isoformat(), "equity": decimal_str(p.equity)} for p in self.equity
            ],
            "windows": [w.to_dict() for w in self.windows],
            "holdout": None if self.holdout is None else self.holdout.to_dict(),
            "diagnostics": self.diagnostics(),
            "skipped": list(self.skipped),
            "warnings": list(self.warnings),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class HoldoutResult:
    """Periode akhir yang disisihkan: tidak dipakai seleksi maupun jendela, dinilai sekali dengan
    set yang dipilih jendela train terakhir (`source_window`)."""

    start: datetime
    end: datetime
    source_window: int | None
    chosen: ParamSet | None
    result: BacktestResult | None
    buy_and_hold_pct: Decimal | None
    skipped_reason: str | None = None  # tidak dijalankan: tanpa set terpilih atau riwayat kurang

    def to_dict(self) -> dict[str, object]:
        result = self.result
        return {
            "label": "final holdout: reserved, never used for selection; report it once",
            "period": [self.start.isoformat(), self.end.isoformat()],
            "source_window": self.source_window,
            "chosen": None if self.chosen is None else _params(self.chosen),
            "skipped_reason": self.skipped_reason,
            "metrics": None if result is None else metrics_dict(result.metrics),
            "window_end_closes": sum(
                1 for t in (result.trades if result else ()) if t.exit_reason == WINDOW_END
            ),
            "buy_and_hold_pct": decimal_str(self.buy_and_hold_pct),
        }
