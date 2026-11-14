"""Monte Carlo resampling trade: deterministik dengan seed, CPU terbatas."""

from decimal import Decimal

import pytest

from taos.eval.monte_carlo import MAX_DRAWS, MIN_RUNS, resample

PNL = [Decimal(x) for x in ("10", "-5", "8", "-12", "20", "-3", "6", "-7", "15", "-2")]
START = Decimal(1000)


def test_same_seed_same_result() -> None:
    assert resample(PNL, START, runs=1000, seed=7) == resample(PNL, START, runs=1000, seed=7)


def _bands(seed: int) -> dict[str, object]:
    return {**resample(PNL, START, runs=1000, seed=seed).to_dict(), "seed": None}


def test_other_seed_differs() -> None:
    # `seed` sendiri dikecualikan: yang dibandingkan hasil simulasinya
    assert _bands(7) != _bands(8)
    assert _bands(7) == _bands(7)


def test_bands_ordered_and_drawdown_nonnegative() -> None:
    mc = resample(PNL, START, runs=1000, seed=1)
    assert mc.return_p5_pct <= mc.return_p50_pct <= mc.return_p95_pct
    assert Decimal(0) <= mc.drawdown_p5_pct <= mc.drawdown_p50_pct <= mc.drawdown_p95_pct
    assert Decimal(0) <= mc.prob_loss <= Decimal(1)
    assert mc.runs == 1000


def test_all_winners_never_lose_and_no_drawdown() -> None:
    mc = resample([Decimal(5)] * 12, START, runs=200, seed=3)
    assert mc.prob_loss == 0
    assert mc.drawdown_p95_pct == 0
    assert mc.return_p5_pct == Decimal("6.00")  # 12 * 5 / 1000


def test_all_losers_always_lose() -> None:
    mc = resample([Decimal(-5)] * 12, START, runs=200, seed=3)
    assert mc.prob_loss == 1
    assert mc.return_p95_pct == Decimal("-6.00")
    assert mc.drawdown_p95_pct == Decimal("6.00")  # 60 / 1000


def test_known_single_path_drawdown() -> None:
    # trade tetap: resampling selalu menghasilkan urutan yang sama, dd = 200/1000
    mc = resample([Decimal(-100), Decimal(-100)], Decimal(1000), runs=100, seed=1)
    assert mc.drawdown_p50_pct == Decimal("20.00")


def test_work_is_bounded_for_many_trades() -> None:
    many = [Decimal(1), Decimal(-1)] * 5000
    mc = resample(many, START, runs=1000, seed=1)
    assert MIN_RUNS <= mc.runs < 1000
    assert mc.runs * len(many) <= MAX_DRAWS


def test_empty_or_bad_start_is_rejected() -> None:
    with pytest.raises(ValueError, match="trade"):
        resample([], START, runs=100, seed=1)
    with pytest.raises(ValueError, match="equity"):
        resample(PNL, Decimal(0), runs=100, seed=1)


def test_to_dict() -> None:
    d = resample(PNL, START, runs=100, seed=1).to_dict()
    assert d["runs"] == 100
    assert set(d) >= {"drawdown_p95_pct", "return_p5_pct", "prob_loss_pct", "seed"}
    assert d["seed"] == "1"
