"""Pemeriksaan overfitting hasil backtest: DSR + Monte Carlo atas trade tertutup."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

from taos.backtest.overfit import Overfit, assess_overfit, overfit_line
from taos.backtest.results import Trade

T0 = datetime(2026, 1, 1, tzinfo=UTC)
START = Decimal(1000)


def _trade(i: int, pnl: str, reason: str = "signal") -> Trade:
    exit_at = None if reason == "open" else T0 + timedelta(hours=i + 1)
    return Trade("BTC/USDT", T0 + timedelta(hours=i), Decimal(100), Decimal(1), exit_at,
                 Decimal(100), reason, Decimal(pnl))  # fmt: skip


def _trades(n: int = 40) -> tuple[Trade, ...]:
    return tuple(_trade(i, "3" if i % 3 else "-2") for i in range(n))


def _assess(trades: tuple[Trade, ...], *, trials: int = 1, seed: int = 11) -> Overfit:
    return assess_overfit(
        trades,
        start_equity=START,
        fee_bps=Decimal(10),
        slippage_bps=Decimal(5),
        trials=trials,
        seed=seed,
    )


def test_counts_only_closed_trades() -> None:
    out = assess_overfit(
        (*_trades(35), _trade(99, "50", "open")),
        start_equity=START,
        fee_bps=Decimal(10),
        slippage_bps=Decimal(5),
        trials=1,
        seed=1,
    )
    assert out.trades == 35


def test_deterministic_with_seed() -> None:
    a, b = _assess(_trades(), seed=5), _assess(_trades(), seed=5)
    assert a == b
    assert a.to_dict() == b.to_dict()


def test_more_trials_lowers_dsr_probability() -> None:
    one = _assess(_trades(), trials=1)
    many = _assess(_trades(), trials=1000)
    assert one.dsr.probability is not None
    assert many.dsr.probability is not None
    assert many.dsr.probability < one.dsr.probability


def test_no_closed_trades_has_no_mc() -> None:
    out = _assess((_trade(0, "5", "open"),))
    assert out.trades == 0
    assert out.monte_carlo is None
    assert out.dsr.probability is None
    assert out.to_dict()["monte_carlo"] is None


def test_to_dict_shape_and_line() -> None:
    out = _assess(_trades(), trials=7)
    data = out.to_dict()
    dsr = cast("dict[str, object]", data["dsr"])
    mc = cast("dict[str, object]", data["monte_carlo"])
    assert data["trades"] == 40
    assert dsr["trials"] == 7
    assert mc["runs"] == 1000
    line = overfit_line(out)
    assert "DSR" in line
    assert "7" in line
    assert "p95" in line
