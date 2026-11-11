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
    # IDR: ekuitas 100 juta x 10% / 30 = 333.333 "USD" kalau dihitung naif — tidak boleh.
    assert idr.llm_budget("live", D(100_000_000)) != D(100_000_000) / 300


# --- review silang B15 -------------------------------------------------------------------


def test_non_usd_live_budget_is_explicit_or_zero() -> None:
    base = _config("IDR")
    llm = base.llm.model_copy(update={"live_budget_usd": D(3)})
    explicit = RiskLimits.from_config(base.model_copy(update={"llm": llm}))
    missing = RiskLimits.from_config(_config("IDR"))

    assert explicit.llm_budget("live", D(100_000_000)) == D(3)
    assert missing.llm_budget("live", D(100_000_000)) == 0  # fail-closed, bukan anggaran riset
    assert missing.llm_budget("paper", D(1)) == missing.llm_research_budget_usd


def test_tightening_keeps_the_base_currency_flag_and_refuses_cap_overrides() -> None:
    import pytest  # noqa: PLC0415

    limits = RiskLimits.from_config(_config("IDR", max_micro_order_quote="250000"))

    assert limits.tightened({"max_order_pct": D(1)}).base_is_usd is False
    with pytest.raises(ValueError, match="cannot be overridden"):
        limits.tightened({"max_micro_order_quote": D(1)})


def test_quote_cap_also_wins_on_a_usd_base() -> None:
    check = _r8(_config("USDT", max_micro_order_quote="12"), "100000")

    assert check.limit == "12"


def test_config_validation_flags_missing_and_too_small_micro_caps() -> None:
    from taos.config.validate import validate_combinations  # noqa: PLC0415

    def issues(base: str, mode: str, **extra: Any) -> list[str]:
        raw: dict[str, Any] = {
            "mode": mode, "base_currency": base,
            "equity_allocation": "100000000" if base == "IDR" else "1000",
            "venues": {"bin": {"type": "ccxt", "exchange": "binance", "min_notional": "100000"
                               if base == "IDR" else "10"}},
            "risk": {"allowlist": {"bin": ["BTC/" + ("IDR" if base == "IDR" else "USDT")]},
                     **extra.pop("risk", {})},
            **extra,
        }  # fmt: skip
        return [i.field for i in validate_combinations(TaosConfig.model_validate(raw))]

    assert "risk.max_micro_order_quote" in issues("IDR", "live_micro")
    assert "risk.max_micro_order_quote" not in issues("IDR", "paper")
    small = issues("IDR", "live_micro", risk={"max_micro_order_quote": "50000"})
    assert "risk.max_micro_order_quote" in small  # < 1.25 x min_notional 100000
    assert "llm.live_budget_usd" in issues("IDR", "live")
    assert "risk.max_micro_order_quote" not in issues("USDT", "live_micro")
