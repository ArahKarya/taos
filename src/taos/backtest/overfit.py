"""Pemeriksaan overfitting hasil backtest: Deflated Sharpe + Monte Carlo atas trade tertutup.

Hanya trade TERTUTUP yang dinilai (sama seperti `edge.py`); posisi terbuka belum punya hasil.
Jumlah percobaan (`trials`) berasal dari registri percobaan (`Significance.trials`), jadi DSR
sudah menghitung semua konfigurasi yang pernah dicoba untuk strategi ini.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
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
    # Asumsi biaya dan periode ikut dilaporkan: gerbang autopilot menolak bukti dengan biaya di
    # bawah nilai profil (fee 0 dari UI web tidak boleh dihitung).
    fee_bps: Decimal | None = None
    slippage_bps: Decimal | None = None
    period: tuple[datetime, datetime] | None = None
    error: str | None = None  # galat tak terduga: blok tetap keluar, gerbang autopilot menolak

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "trades": self.trades,
            "fee_bps": None if self.fee_bps is None else format(self.fee_bps, "f"),
            "slippage_bps": None if self.slippage_bps is None else format(self.slippage_bps, "f"),
            "period": None if self.period is None else {"from": self.period[0].isoformat(),
                                                        "to": self.period[1].isoformat()},
            "dsr": self.dsr.to_dict(),
            "monte_carlo": None if self.monte_carlo is None else self.monte_carlo.to_dict(),
        }  # fmt: skip
        if self.error is not None:
            out["error"] = self.error
        return out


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
    period: tuple[datetime, datetime] | None = None,
) -> Overfit:
    closed = [t for t in trades if t.exit_reason != "open" and t.exit_at is not None]
    returns = [float(t.ret) for t in sig_trades(closed, fee_bps=fee_bps, slippage_bps=slippage_bps)]
    dsr = deflated_sharpe(returns, trials=trials, trial_sharpe_var=trial_sharpe_var)
    mc = None
    if closed and start_equity > 0:
        mc = resample([t.pnl for t in closed], start_equity, runs=runs, seed=seed)
    return Overfit(len(closed), dsr, mc, fee_bps, slippage_bps, period)


def guard(make: Callable[[], Overfit]) -> Overfit:
    """Galat matematika tak terduga tidak boleh membuang hasil backtest atau melewati pencatatan
    percobaan: blok keluar dengan `error` (gerbang autopilot menolaknya)."""
    try:
        return make()
    except (ValueError, ArithmeticError) as exc:  # OverflowError termasuk ArithmeticError
        empty = deflated_sharpe([], trials=1)
        return Overfit(0, empty, None, error=f"{type(exc).__name__}: {str(exc)[:120]}")


def overfit_for_run(result: BacktestResult, sig: Significance) -> Overfit:
    """Percobaan dan seed dari penilaian edge (`sig`): hasil sama untuk seed sama."""
    options = result.options

    def make() -> Overfit:
        return assess_overfit(
            result.trades,
            start_equity=result.metrics.start_equity,
            fee_bps=options.fee_bps,
            slippage_bps=options.slippage_bps,
            trials=sig.trials,
            seed=sig.seed,
            period=(options.start, options.end),
        )

    return guard(make)


def overfit_for_walkforward(result: WalkForwardResult, sig: Significance) -> Overfit:
    """Hanya trade out-of-sample jendela yang dijahit (seperti `assess_walkforward`)."""
    oos = [t for w in result.windows if w.out_of_sample for t in w.out_of_sample.trades]
    options = result.options

    def make() -> Overfit:
        return assess_overfit(
            oos,
            start_equity=result.out_of_sample.start_equity,
            fee_bps=options.fee_bps,
            slippage_bps=options.slippage_bps,
            trials=sig.trials,
            seed=sig.seed,
            period=(options.start, options.end),
        )

    return guard(make)


def overfit_line(found: Overfit) -> str:
    """Satu baris teks untuk terminal."""
    if found.error is not None:
        return f"Overfit check: failed ({found.error}); the result above is unaffected"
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
