"""Pemeriksaan overfitting hasil backtest: Deflated Sharpe + Monte Carlo atas trade tertutup.

Hanya trade TERTUTUP yang dinilai (sama seperti `edge.py`); posisi terbuka belum punya hasil.
Jumlah percobaan (`trials`) berasal dari registri percobaan (`Significance.trials`), jadi DSR
sudah menghitung semua konfigurasi yang pernah dicoba untuk strategi ini.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from taos.backtest.edge import sig_trades
from taos.backtest.harness_results import WalkForwardResult
from taos.backtest.results import BacktestResult, Trade
from taos.eval.deflated_sharpe import DeflatedSharpe, deflated_sharpe
from taos.eval.monte_carlo import DEFAULT_RUNS, MonteCarlo, resample
from taos.eval.significance import Significance

__all__ = [
    "Overfit",
    "assess_overfit",
    "overfit_for_run",
    "overfit_for_walkforward",
    "overfit_line",
]


@dataclass(frozen=True)
class Overfit:
    trades: int  # trade tertutup yang dinilai
    dsr: DeflatedSharpe
    monte_carlo: MonteCarlo | None  # None bila tak ada trade tertutup

    def to_dict(self) -> dict[str, object]:
        return {
            "trades": self.trades,
            "dsr": self.dsr.to_dict(),
            "monte_carlo": None if self.monte_carlo is None else self.monte_carlo.to_dict(),
        }


def assess_overfit(  # noqa: PLR0913 - trade, ekuitas awal, biaya, percobaan, seed
    trades: Sequence[Trade],
    *,
    start_equity: Decimal,
    fee_bps: Decimal,
    slippage_bps: Decimal,
    trials: int,
    seed: int,
    runs: int = DEFAULT_RUNS,
    trial_sharpe_var: float | None = None,
) -> Overfit:
    closed = [t for t in trades if t.exit_reason != "open" and t.exit_at is not None]
    returns = [float(t.ret) for t in sig_trades(closed, fee_bps=fee_bps, slippage_bps=slippage_bps)]
    dsr = deflated_sharpe(returns, trials=trials, trial_sharpe_var=trial_sharpe_var)
    mc = None
    if closed and start_equity > 0:
        mc = resample([t.pnl for t in closed], start_equity, runs=runs, seed=seed)
    return Overfit(len(closed), dsr, mc)


def overfit_for_run(result: BacktestResult, sig: Significance) -> Overfit:
    """Percobaan dan seed dari penilaian edge (`sig`): hasil sama untuk seed sama."""
    return assess_overfit(
        result.trades,
        start_equity=result.metrics.start_equity,
        fee_bps=result.options.fee_bps,
        slippage_bps=result.options.slippage_bps,
        trials=sig.trials,
        seed=sig.seed,
    )


def overfit_for_walkforward(result: WalkForwardResult, sig: Significance) -> Overfit:
    """Hanya trade out-of-sample jendela yang dijahit (seperti `assess_walkforward`)."""
    oos = [t for w in result.windows if w.out_of_sample for t in w.out_of_sample.trades]
    return assess_overfit(
        oos,
        start_equity=result.out_of_sample.start_equity,
        fee_bps=result.options.fee_bps,
        slippage_bps=result.options.slippage_bps,
        trials=sig.trials,
        seed=sig.seed,
    )


def overfit_line(found: Overfit) -> str:
    """Satu baris teks untuk terminal."""
    dsr, mc = found.dsr.to_dict(), found.monte_carlo
    prob = dsr["probability"]
    head = (f"Overfit check: DSR {prob} (over {found.dsr.trials} trials) · {found.trades} closed"
            " trades")  # fmt: skip
    if prob is None:
        head = f"Overfit check: DSR n/a (too few or flat trades) · {found.trades} closed trades"
    if mc is None:
        return head
    d = mc.to_dict()
    return (f"{head} · Monte Carlo {mc.runs} runs: max drawdown p95 {d['drawdown_p95_pct']}%"
            f" (p50 {d['drawdown_p50_pct']}%) · return p5 {d['return_p5_pct']}% /"
            f" p50 {d['return_p50_pct']}% / p95 {d['return_p95_pct']}% · loss probability"
            f" {d['prob_loss_pct']}%")  # fmt: skip
