"""Gerbang overfitting aktivasi: memblokir di uang sungguhan, advisori di profil lain."""

import dataclasses
from datetime import timedelta
from decimal import Decimal

import pytest

from taos.autopilot import overfit_gate
from taos.autopilot.decision import Proposal
from taos.autopilot.overfit_gate import (
    MAX_AGE,
    MAX_MC_P95_DRAWDOWN_PCT,
    MIN_DSR_PROBABILITY,
    MIN_TRADES,
    OverfitFacts,
    check,
    parse_overfit,
)
from taos.autopilot.validator import validate_one
from taos.config.autopilot_schema import AutopilotConfig
from tests.unit.autopilot.helpers import NOW, PASSING_OVERFIT, facts, skill

DRAFT = skill("ema-trend")
GOOD = PASSING_OVERFIT
CODES = [
    ("trades", MIN_TRADES - 1, "insufficient_trades"),
    ("dsr_probability", Decimal("0.94"), "overfit_dsr_low"),
    ("dsr_probability", None, "overfit_dsr_low"),
    ("mc_p95_drawdown_pct", MAX_MC_P95_DRAWDOWN_PCT + 1, "overfit_drawdown_high"),
    ("mc_p95_drawdown_pct", None, "overfit_drawdown_high"),
    ("fee_bps", Decimal(0), "overfit_costs_low"),
    ("fee_bps", None, "overfit_costs_low"),
    ("slippage_bps", Decimal(0), "overfit_costs_low"),
    ("finished_at", NOW - MAX_AGE - timedelta(seconds=1), "overfit_stale"),
    ("finished_at", None, "overfit_stale"),
]


def _verdict(overfit: dict[str, OverfitFacts], *, real: bool, **changes: object):
    proposal = Proposal("activate", {"strategy": "ema-trend", "reason": "ok"})
    extra = {"evidence_ok": {"ema-trend": True}} if real else {}
    return validate_one(
        proposal, facts(DRAFT, overfit=overfit, real_money=real, **extra, **changes)
    )


def _code(overfit: dict[str, OverfitFacts], *, real: bool, **changes: object) -> str:
    verdict = _verdict(overfit, real=real, **changes)
    return "ok" if verdict.ok else verdict.code


def test_constants() -> None:
    assert Decimal("0.95") == MIN_DSR_PROBABILITY
    assert MIN_TRADES >= 30
    assert Decimal(0) < MAX_MC_P95_DRAWDOWN_PCT <= Decimal(50)
    assert timedelta(days=30) == MAX_AGE


def _check(found: OverfitFacts | None) -> tuple[str, str] | None:
    return check(found, now=NOW, min_fee_bps=Decimal(10), min_slippage_bps=Decimal(5))


def test_good_evidence_passes_everywhere() -> None:
    assert _check(GOOD) is None
    assert _code({"ema-trend": GOOD}, real=True) == "ok"
    assert _code({"ema-trend": GOOD}, real=False) == "ok"
    assert _verdict({"ema-trend": GOOD}, real=False).detail == ""


def test_no_evidence_fails_closed_on_real_money() -> None:
    assert _check(None) is not None
    assert _code({}, real=True) == "overfit_unchecked"


@pytest.mark.parametrize(("field", "value", "code"), CODES)
def test_real_money_rejects_each_code(field: str, value: object, code: str) -> None:
    bad = dataclasses.replace(GOOD, **{field: value})
    assert _code({"ema-trend": bad}, real=True) == code


@pytest.mark.parametrize(("field", "value", "code"), CODES)
def test_paper_and_testnet_pass_with_advisory(field: str, value: object, code: str) -> None:
    bad = dataclasses.replace(GOOD, **{field: value})
    verdict = _verdict({"ema-trend": bad}, real=False)
    assert verdict.ok
    assert verdict.detail.startswith(f"{code}: advisory")


def test_paper_without_evidence_is_advisory_unchecked() -> None:
    verdict = _verdict({}, real=False)
    assert verdict.ok
    assert verdict.detail.startswith("overfit_unchecked: advisory")


def test_dsr_at_threshold_passes() -> None:
    edge = dataclasses.replace(GOOD, dsr_probability=MIN_DSR_PROBABILITY)
    assert _code({"ema-trend": edge}, real=True) == "ok"


def test_age_at_limit_passes() -> None:
    edge = dataclasses.replace(GOOD, finished_at=NOW - MAX_AGE)
    assert _code({"ema-trend": edge}, real=True) == "ok"


def test_costs_follow_the_profile_floor() -> None:
    cheap = dataclasses.replace(GOOD, fee_bps=Decimal(5))
    assert _code({"ema-trend": cheap}, real=True, min_fee_bps=Decimal(5)) == "ok"
    assert _code({"ema-trend": cheap}, real=True, min_fee_bps=Decimal(10)) == "overfit_costs_low"


def test_dev_mode_is_irrelevant_either_way() -> None:
    config = AutopilotConfig(enabled=True, dev_mode=True)
    low = dataclasses.replace(GOOD, dsr_probability=Decimal("0.1"))
    assert _code({"ema-trend": low}, real=False, config=config) == "ok"
    assert _verdict({"ema-trend": low}, real=False, config=config).detail.startswith(
        "overfit_dsr_low"
    )


def test_thresholds_are_not_proposal_fields() -> None:
    proposal = Proposal(
        "activate",
        {"strategy": "ema-trend", "reason": "ok", "min_dsr": 0, "max_drawdown": 99},
    )
    verdict = validate_one(proposal, facts(DRAFT, overfit={"ema-trend": GOOD}))
    assert not verdict.ok
    assert verdict.code == "forbidden_field"


def test_other_actions_not_gated() -> None:
    proposal = Proposal("hold", {"reason": "ok"})
    assert validate_one(proposal, facts(DRAFT)).ok


def _block(**changes: object) -> dict[str, object]:
    block: dict[str, object] = {
        "trades": 45,
        "fee_bps": "10",
        "slippage_bps": "5",
        "dsr": {"probability": "0.9712", "observations": 44},
        "monte_carlo": {"drawdown_p95_pct": "12.50"},
    }
    return {**block, **changes}


def test_parse_overfit_reads_result_block_and_counts_dsr_observations() -> None:
    parsed = parse_overfit(_block())
    assert parsed == OverfitFacts(44, Decimal("0.9712"), Decimal("12.50"), Decimal(10), Decimal(5))


@pytest.mark.parametrize(
    "block",
    [None, "x", [], {"trades": "x"}, {"trades": True}, {"trades": -1}, {"trades": 10**6 + 1},
     _block(error="boom")],
)  # fmt: skip
def test_parse_overfit_rejects_garbage(block: object) -> None:
    assert parse_overfit(block) is None


@pytest.mark.parametrize(
    "dsr",
    [{"probability": True}, {"probability": "1.5"}, {"probability": "-0.1"},
     {"probability": "NaN"}, {"probability": "1e3"}, {"probability": 1}, {"probability": "0.9 "}],
)  # fmt: skip
def test_parse_overfit_probability_must_be_strict_and_in_range(dsr: object) -> None:
    parsed = parse_overfit(_block(dsr=dsr))
    assert parsed is not None
    assert parsed.dsr_probability is None


@pytest.mark.parametrize("value", [True, "101", "-1", "Infinity", "1e2", 5])
def test_parse_overfit_drawdown_must_be_strict_and_in_range(value: object) -> None:
    parsed = parse_overfit(_block(monte_carlo={"drawdown_p95_pct": value}))
    assert parsed is not None
    assert parsed.mc_p95_drawdown_pct is None


def test_parse_overfit_costs_must_be_strict() -> None:
    parsed = parse_overfit(_block(fee_bps=True, slippage_bps="NaN"))
    assert parsed is not None
    assert (parsed.fee_bps, parsed.slippage_bps) == (None, None)


def test_parse_overfit_tolerates_missing_numbers() -> None:
    parsed = parse_overfit({"trades": 45, "dsr": {"probability": None}, "monte_carlo": None})
    assert parsed == OverfitFacts(45, None, None)


def test_module_has_no_setter() -> None:
    assert not any(n.startswith(("set_", "configure")) for n in dir(overfit_gate))
