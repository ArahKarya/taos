"""Edge vs entry acak untuk hasil backtest (Q1 §2, B64): jembatan hasil backtest → `significance`.

`SigTrade.ret` = `Trade.pnl / (entry_price * qty)`. `Trade.pnl` sudah bersih dari fee (journal
OMS) dan slippage (sudah ada di harga fill VWAP), jadi rasio ini persis "return bersih per notional
masuk" tanpa menghitung ulang fee dari harga, yang akan salah untuk fee beli dalam aset base.
`cost` = 2 * (fee + slippage) bps: biaya pulang-pergi yang juga dibebankan ke entry acak.

Hanya trade TERTUTUP yang dinilai; posisi terbuka (`exit_reason == "open"`) belum punya hasil.
Harga untuk model nol hanya candle tertutup timeframe strategi di periode yang dinilai.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from taos.backtest.harness_exec import closes_at
from taos.backtest.results import BacktestData, Trade
from taos.eval.significance import (
    DEFAULT_RUNS,
    MAX_RUNS,
    MAX_SEED,
    MIN_RUNS,
    PriceSeries,
    Significance,
    SigTrade,
    default_seed,
    significance,
)
from taos.eval.trials import Source, Trial

__all__ = [
    "EdgeOptions",
    "TrialPlan",
    "edge_line",
    "evaluate",
    "price_series",
    "sig_trades",
]

_BPS = Decimal(10_000)
_ZERO = Decimal(0)

Kind = Literal["run", "sweep", "walkforward"]


@dataclass(frozen=True)
class EdgeOptions:
    runs: int = DEFAULT_RUNS
    seed: int | None = None  # None = `default_seed(...)`
    record: bool = True  # False: `--no-record` (job web: daemon yang mencatat)

    def __post_init__(self) -> None:
        if not MIN_RUNS <= self.runs <= MAX_RUNS:
            raise ValueError(f"--mc-runs must be between {MIN_RUNS} and {MAX_RUNS}")
        if self.seed is not None and not 0 <= self.seed <= MAX_SEED:
            raise ValueError(f"--seed must be between 0 and {MAX_SEED}")


@dataclass(frozen=True)
class TrialPlan:
    """Percobaan yang sedang dinilai; menjadi blok JSON `trial` dan baris registri."""

    strategy: str
    spec_sha: str
    grid_key: str
    configs: int
    kind: Kind
    period: str  # "from/to"

    def to_dict(self) -> dict[str, object]:
        return {"spec_sha": self.spec_sha, "grid_key": self.grid_key, "configs": self.configs,
                "kind": self.kind}  # fmt: skip

    def trial(self, source: Source) -> Trial:
        return Trial(self.strategy, self.spec_sha, self.grid_key, self.configs, self.kind,
                     source, self.period)  # fmt: skip


def sig_trades(
    trades: Iterable[Trade], *, fee_bps: Decimal, slippage_bps: Decimal
) -> tuple[SigTrade, ...]:
    cost = 2 * (fee_bps + slippage_bps) / _BPS
    out: list[SigTrade] = []
    for t in trades:
        notional = t.entry_price * t.qty
        if t.exit_reason == "open" or t.exit_at is None or notional <= _ZERO:
            continue
        out.append(SigTrade(t.symbol, t.side, t.entry_at, t.exit_at, t.pnl / notional, cost))
    return tuple(out)


def price_series(
    data: BacktestData, symbols: Sequence[str], timeframe: str, period: tuple[datetime, datetime]
) -> dict[str, PriceSeries]:
    start, end = period
    out: dict[str, PriceSeries] = {}
    for symbol in symbols:
        bars = [c for c in data.candles.get((symbol, timeframe), ())
                if c.open_time >= start and closes_at(c) <= end]  # fmt: skip
        out[symbol] = PriceSeries(tuple(c.open_time for c in bars), tuple(c.close for c in bars))
    return out


def evaluate(  # noqa: PLR0913 - trade, harga, identitas strategi, dan opsi uji
    trades: Sequence[SigTrade],
    prices: dict[str, PriceSeries],
    *,
    version: str,
    period: tuple[datetime, datetime],
    plan: TrialPlan,
    trials: int,
    options: EdgeOptions,
) -> Significance:
    start, end = (p.isoformat() for p in period)
    seed = options.seed
    if seed is None:
        seed = default_seed(plan.strategy, version, start, end, len(trades))
    return significance(trades, prices, runs=options.runs, seed=seed, trials=trials)


def edge_line(sig: Significance) -> str:
    """Satu baris teks (spesifikasi Q1 §2)."""
    shown = sig.to_dict()
    tail = f"{sig.trades} trades / {sig.episodes} episodes"
    if sig.p_value is None:
        return f"Edge vs random: no closed trades → not enough data · {tail}"
    p = f"p={shown['p_value']}"
    if sig.trials > 1:
        p += f" (adjusted for {sig.trials} configs: {shown['p_adjusted']})"
    verdict = "not enough data (insufficient)" if sig.status == "insufficient" else sig.status
    return f"Edge vs random: {p} → {verdict} · {tail}"
