"""Batas risiko berdenominasi USD pada profil bermata uang dasar non-USD (IDR, B50).

TAOS tidak punya sumber kurs, jadi batas USD tidak boleh dibandingkan langsung dengan nilai IDR:
- R8 live_micro memakai `max_micro_order_quote` (mata uang dasar) bila diisi; profil non-USD tanpa
  nilai itu ditolak (fail-closed), bukan memakai plafon "15" yang berarti 15 IDR.
- R17 mode live: anggaran = ekuitas x rasio hanya bila mata uang dasar USD; selain itu memakai
  `research_budget_usd` (lebih ketat, tidak pernah lebih longgar).
"""

from decimal import Decimal
from typing import Any

from taos.config.schema import TaosConfig
from taos.risk.engine import RiskEngine
from taos.risk.snapshot import RiskLimits
from tests.unit.risk import factory as f

D = Decimal


def _config(base: str, **risk: Any) -> TaosConfig:
    return TaosConfig.model_validate({
        "base_currency": base,
        "equity_allocation": "100000000" if base == "IDR" else "1000",
        "risk": {"allowlist": {"paper": list(f.SYMBOLS)}, **risk},
    })  # fmt: skip


def _micro_snapshot(equity: str) -> Any:
    return f.snapshot(mode="live_micro", venue_kinds={"paper": "ccxt"}, equity=D(equity),
                      day_start_equity=D(equity), peak_equity=D(equity),
                      llm_cost_today=D(0))  # fmt: skip


def _r8(config: TaosConfig, equity: str) -> Any:
    engine = RiskEngine(RiskLimits.from_config(config), config_hash="h" * 64)
    decision = engine.evaluate(f.intent(), _micro_snapshot(equity))
    return next(c for c in decision.checks if c.name == "R8")


def test_usd_profile_keeps_the_usd_micro_cap() -> None:
    check = _r8(_config("USDT"), "100000")

    assert check.limit == "15"


def test_non_usd_profile_without_a_base_currency_cap_is_refused() -> None:
    check = _r8(_config("IDR"), "100000000")

    assert not check.passed
    assert "max_micro_order_quote" in check.detail


def test_non_usd_profile_uses_the_base_currency_cap() -> None:
    check = _r8(_config("IDR", max_micro_order_quote="250000"), "100000000")

    assert check.limit == "250000"


def test_live_llm_budget_from_equity_only_for_usd_bases() -> None:
    usd = RiskLimits.from_config(_config("USDT"))
    idr = RiskLimits.from_config(_config("IDR"))

    assert usd.llm_budget("live", D(6000)) == D(20)
    # IDR: ekuitas 100 juta x 10% / 30 = 333.333 "USD" kalau dihitung naif — harus anggaran riset.
    assert idr.llm_budget("live", D(100_000_000)) == idr.llm_research_budget_usd
