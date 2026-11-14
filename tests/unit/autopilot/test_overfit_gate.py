"""Gerbang overfitting aktivasi (kode, bukan prompt): DSR, drawdown Monte Carlo, jumlah trade."""

import dataclasses
from decimal import Decimal

import pytest

from taos.autopilot import overfit_gate
from taos.autopilot.decision import Proposal
from taos.autopilot.overfit_gate import (
    MAX_MC_P95_DRAWDOWN_PCT,
    MIN_DSR_PROBABILITY,
    MIN_TRADES,
    OverfitFacts,
    check,
    parse_overfit,
)
from taos.autopilot.validator import validate_one
from taos.config.autopilot_schema import AutopilotConfig
from tests.unit.autopilot.helpers import facts, skill

DRAFT = skill("ema-trend")
GOOD = OverfitFacts(60, Decimal("0.99"), Decimal("10"))


def _code(overfit: dict[str, OverfitFacts], **changes: object) -> str:
    proposal = Proposal("activate", {"strategy": "ema-trend", "reason": "ok"})
    verdict = validate_one(proposal, facts(DRAFT, overfit=overfit, **changes))
    return "ok" if verdict.ok else verdict.code


def test_constants() -> None:
    assert Decimal("0.95") == MIN_DSR_PROBABILITY
    assert MIN_TRADES >= 30
    assert Decimal(0) < MAX_MC_P95_DRAWDOWN_PCT <= Decimal(50)


def test_good_evidence_passes() -> None:
    assert check(GOOD) is None
    assert _code({"ema-trend": GOOD}) == "ok"


def test_no_evidence_fails_closed() -> None:
    assert check(None) is not None
    assert _code({}) == "overfit_unchecked"


def test_too_few_trades_is_insufficient_trades() -> None:
    few = dataclasses.replace(GOOD, trades=MIN_TRADES - 1)
    assert _code({"ema-trend": few}) == "insufficient_trades"


def test_low_dsr_rejected() -> None:
    low = dataclasses.replace(GOOD, dsr_probability=Decimal("0.94"))
    assert _code({"ema-trend": low}) == "overfit_dsr_low"
    none = dataclasses.replace(GOOD, dsr_probability=None)
    assert _code({"ema-trend": none}) == "overfit_dsr_low"


def test_dsr_at_threshold_passes() -> None:
    edge = dataclasses.replace(GOOD, dsr_probability=MIN_DSR_PROBABILITY)
    assert _code({"ema-trend": edge}) == "ok"


def test_high_drawdown_rejected() -> None:
    wild = dataclasses.replace(GOOD, mc_p95_drawdown_pct=MAX_MC_P95_DRAWDOWN_PCT + 1)
    assert _code({"ema-trend": wild}) == "overfit_drawdown_high"
    missing = dataclasses.replace(GOOD, mc_p95_drawdown_pct=None)
    assert _code({"ema-trend": missing}) == "overfit_drawdown_high"


def test_dev_mode_does_not_bypass() -> None:
    config = AutopilotConfig(enabled=True, dev_mode=True)
    low = dataclasses.replace(GOOD, dsr_probability=Decimal("0.1"))
    assert _code({"ema-trend": low}, config=config) == "overfit_dsr_low"
    assert _code({}, config=config) == "overfit_unchecked"


def test_thresholds_are_not_proposal_fields() -> None:
    proposal = Proposal("activate", {"strategy": "ema-trend", "reason": "ok",
                                     "min_dsr": 0, "max_drawdown": 99})  # fmt: skip
    verdict = validate_one(proposal, facts(DRAFT, overfit={"ema-trend": GOOD}))
    assert not verdict.ok
    assert verdict.code == "forbidden_field"


def test_other_actions_not_gated() -> None:
    proposal = Proposal("hold", {"reason": "ok"})
    assert validate_one(proposal, facts(DRAFT)).ok


def test_parse_overfit_reads_result_block() -> None:
    block = {"trades": 45, "dsr": {"probability": "0.9712"},
             "monte_carlo": {"drawdown_p95_pct": "12.50"}}  # fmt: skip
    assert parse_overfit(block) == OverfitFacts(45, Decimal("0.9712"), Decimal("12.50"))


@pytest.mark.parametrize("block", [None, "x", [], {"trades": "x"}, {"trades": True}])
def test_parse_overfit_rejects_garbage(block: object) -> None:
    assert parse_overfit(block) is None


def test_parse_overfit_tolerates_missing_numbers() -> None:
    parsed = parse_overfit({"trades": 45, "dsr": {"probability": None}, "monte_carlo": None})
    assert parsed == OverfitFacts(45, None, None)


def test_module_has_no_setter() -> None:
    assert not any(n.startswith(("set_", "configure")) for n in dir(overfit_gate))
