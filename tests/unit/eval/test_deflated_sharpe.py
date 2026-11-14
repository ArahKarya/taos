"""Deflated Sharpe Ratio (Bailey & López de Prado 2014): angka rujukan dihitung dari rumus."""

import math

import pytest

from taos.eval.deflated_sharpe import (
    DeflatedSharpe,
    deflated_sharpe,
    expected_max_sharpe,
    redeflate,
    sharpe_probability,
)

RETURNS = [0.02, -0.01, 0.03, 0.01, -0.005, 0.015, 0.02, -0.01, 0.025, 0.01] * 5


def test_expected_max_sharpe_known_value() -> None:
    # N=10, var=1: (1-g)*z(0.9) + g*z(1-1/(10e)) = 0.4227843*1.2815516 + 0.5772157*1.7892418
    assert expected_max_sharpe(10, 1.0) == pytest.approx(1.5745983, abs=1e-6)
    # skala dengan akar varians: var=0.01 -> x0.1
    assert expected_max_sharpe(10, 0.01) == pytest.approx(0.15745983, abs=1e-7)


def test_expected_max_sharpe_single_trial_is_zero() -> None:
    assert expected_max_sharpe(1, 0.5) == 0.0
    assert expected_max_sharpe(0, 0.5) == 0.0


def test_expected_max_sharpe_grows_with_trials() -> None:
    values = [expected_max_sharpe(n, 0.04) for n in (2, 10, 100, 1000)]
    assert values == sorted(values)
    assert len(set(values)) == 4


def test_probability_normal_returns_reference() -> None:
    # sr=0.5, T=100, skew=0, kurt=3, benchmark=0.15745983 -> z=3.2132, Phi=0.99934393
    p = sharpe_probability(0.5, 100, 0.0, 3.0, benchmark=0.15745983013457499)
    assert p == pytest.approx(0.9993439, abs=1e-6)


def test_probability_skew_and_fat_tails_lower_confidence() -> None:
    # sr=0.2, T=50, skew=-1, kurt=6: penyebut sqrt(1.25), z=1.2522, Phi=0.8947511
    p = sharpe_probability(0.2, 50, -1.0, 6.0, benchmark=0.0)
    assert p == pytest.approx(0.8947511, abs=1e-6)
    assert p < sharpe_probability(0.2, 50, 0.0, 3.0, benchmark=0.0)


def test_probability_degenerate_variance_term_is_zero() -> None:
    # 1 - skew*sr + (kurt-1)/4*sr^2 <= 0 tidak valid: fail-closed 0
    assert sharpe_probability(10.0, 50, 5.0, 1.0, benchmark=0.0) == 0.0


def test_more_trials_lowers_dsr() -> None:
    few = deflated_sharpe(RETURNS, trials=1)
    many = deflated_sharpe(RETURNS, trials=500)
    assert few.probability is not None
    assert many.probability is not None
    assert many.probability < few.probability
    assert many.benchmark > few.benchmark == 0.0


def test_trial_variance_used_when_given() -> None:
    wide = deflated_sharpe(RETURNS, trials=50, trial_sharpe_var=0.5)
    narrow = deflated_sharpe(RETURNS, trials=50, trial_sharpe_var=0.001)
    assert wide.benchmark > narrow.benchmark
    assert narrow.benchmark == pytest.approx(expected_max_sharpe(50, 0.001))
    assert narrow.variance_source == "given"


def test_fields_from_returns() -> None:
    returns = [0.01, 0.03, -0.01, 0.02]
    out = deflated_sharpe(returns, trials=1)
    mean = sum(returns) / 4
    sd = math.sqrt(sum((r - mean) ** 2 for r in returns) / 3)
    assert out.sharpe == pytest.approx(mean / sd)
    assert out.observations == 4


@pytest.mark.parametrize("returns", [[], [0.01], [0.01, 0.01, 0.01], [0.0, 0.0]])
def test_too_short_or_flat_has_no_probability(returns: list[float]) -> None:
    out = deflated_sharpe(returns, trials=3)
    assert isinstance(out, DeflatedSharpe)
    assert out.probability is None


def test_to_dict_is_json_ready() -> None:
    d = deflated_sharpe([0.01, 0.03, -0.01, 0.02, 0.015], trials=4).to_dict()
    assert d["trials"] == 4
    assert isinstance(d["probability"], str)
    assert d["variance_source"] == "estimated"


def test_near_constant_returns_have_no_probability() -> None:
    returns = [0.01] * 30 + [0.01 + 1e-17] * 10
    assert deflated_sharpe(returns, trials=3).probability is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_non_finite_returns_have_no_probability(bad: float) -> None:
    out = deflated_sharpe([0.01, bad, 0.02, 0.03], trials=3)
    assert out.probability is None
    assert out.sharpe is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_inputs_to_probability_are_zero(bad: float) -> None:
    assert sharpe_probability(bad, 50, 0.0, 3.0, benchmark=0.0) == 0.0
    assert sharpe_probability(0.2, 50, bad, 3.0, benchmark=0.0) == 0.0
    assert sharpe_probability(0.2, 50, 0.0, 3.0, benchmark=bad) == 0.0


def test_redeflate_matches_a_direct_run_with_more_trials() -> None:
    base = deflated_sharpe(RETURNS, trials=1)
    assert base.sharpe is not None
    assert base.skewness is not None
    assert base.kurtosis is not None
    var = base.variance
    assert var is not None
    again = redeflate(
        sharpe=base.sharpe, observations=base.observations, skewness=base.skewness,
        kurtosis=base.kurtosis, variance=var, trials=50,
    )  # fmt: skip
    assert again == pytest.approx(deflated_sharpe(RETURNS, trials=50).probability)


def test_to_dict_carries_inputs_for_redeflation() -> None:
    d = deflated_sharpe(RETURNS, trials=5).to_dict()
    assert {"observations", "variance", "skewness", "kurtosis", "sharpe"} <= set(d)
