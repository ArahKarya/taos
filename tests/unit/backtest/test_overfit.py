"""Pemeriksaan overfitting hasil backtest: DSR + Monte Carlo atas trade tertutup."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

import pytest

from taos.backtest.overfit import Overfit, assess_overfit, guard, overfit_line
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


def _boom(*_a: object, **_k: object) -> Overfit:
    raise OverflowError("too big")


@pytest.mark.parametrize("error", [ValueError, ArithmeticError, OverflowError])
def test_guard_turns_unexpected_math_errors_into_an_error_block(error: type[Exception]) -> None:
    def make() -> Overfit:
        raise error("x")

    out = guard(make)
    assert out.error is not None
    assert out.to_dict()["error"] == out.error
    assert out.monte_carlo is None


def test_guard_passes_a_result_through() -> None:
    ok = _assess(_trades())
    assert guard(lambda: ok) is ok


def test_block_carries_costs_and_period() -> None:
    period = (T0, T0 + timedelta(days=90))
    out = assess_overfit(
        _trades(), start_equity=START, fee_bps=Decimal(10), slippage_bps=Decimal(5), trials=1,
        seed=1, period=period,
    )  # fmt: skip
    data = out.to_dict()
    assert data["fee_bps"] == "10"
    assert data["slippage_bps"] == "5"
    assert data["period"] == {"from": period[0].isoformat(), "to": period[1].isoformat()}


def test_trades_counts_dsr_observations_not_zero_notional_trades() -> None:
    zero = Trade("BTC/USDT", T0, Decimal(0), Decimal(0), T0 + timedelta(hours=1), Decimal(0),
                 "signal", Decimal(1))  # fmt: skip
    out = _assess((*_trades(35), zero))
    assert out.dsr.observations == 35
