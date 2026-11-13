"""A1 §3 + §6: setiap aksi terlarang ditolak validator kode (bukan prompt)."""

from datetime import timedelta
from decimal import Decimal

import pytest

from taos.autopilot.decision import Proposal
from taos.autopilot.validator import validate_all, validate_one
from taos.config.autopilot_schema import AutopilotConfig
from tests.unit.autopilot.helpers import NOW, facts, skill

DRAFT = skill("ema-trend")
ACTIVE = skill("live-one", status="active")
WATCH = skill("watch-one", status="watch")
R = "evidence says so"


def _p(action: str, **fields: object) -> Proposal:
    return Proposal(action, {"reason": R, **fields})


def _code(proposal: Proposal, *texts: str, **changes: object) -> str:
    verdict = validate_one(proposal, facts(*(texts or (DRAFT, ACTIVE, WATCH)), **changes))
    return "ok" if verdict.ok else verdict.code


# --- katalog --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["kill", "resume", "settings-apply", "promote", "set_risk", ""])
def test_unknown_action_names_are_rejected(name: str) -> None:
    assert _code(Proposal(name, {"reason": R})) == "unknown_action"


def test_hold_is_always_allowed() -> None:
    assert _code(_p("hold")) == "ok"


def test_reason_is_required() -> None:
    assert _code(Proposal("hold", {})) == "bad_reason"
    assert _code(Proposal("hold", {"reason": "x" * 501})) == "bad_reason"


def test_unknown_keys_are_forbidden_fields() -> None:
    assert _code(_p("pause", strategy="live-one", leverage=5)) == "forbidden_field"


def test_unknown_strategy() -> None:
    assert _code(_p("activate", strategy="nope")) == "unknown_strategy"
    assert _code(_p("pause", strategy=7)) == "unknown_strategy"


# --- activate -------------------------------------------------------------------------------


def test_activate_a_draft_or_watch_strategy() -> None:
    assert _code(_p("activate", strategy="ema-trend")) == "ok"
    assert _code(_p("activate", strategy="watch-one")) == "ok"
    assert _code(_p("activate", strategy="live-one")) == "bad_status"


def test_activate_respects_max_active() -> None:
    one = AutopilotConfig(enabled=True, max_active=1)

    assert _code(_p("activate", strategy="ema-trend"), config=one) == "max_active"


def test_max_active_counts_earlier_actions_in_the_same_cycle() -> None:
    two = AutopilotConfig(enabled=True, max_active=2)
    verdicts = validate_all(
        (_p("activate", strategy="ema-trend"), _p("activate", strategy="watch-one")),
        facts(DRAFT, ACTIVE, WATCH, config=two),
    )

    assert [v.code for v in verdicts] == ["ok", "max_active"]


def test_activate_needs_symbols_and_venue_on_the_allowlist() -> None:
    off_list = skill("doge", symbols="[DOGE/USDT]")
    other_venue = skill("elsewhere", extra="venues: [binance]\n")

    assert _code(_p("activate", strategy="doge"), off_list) == "not_allowlisted"
    assert _code(_p("activate", strategy="elsewhere"), other_venue) == "not_allowlisted"


def test_agent_strategies_activate_on_paper_only() -> None:
    agent = skill("agent-made", created_by="agent")

    assert _code(_p("activate", strategy="agent-made"), agent) == "ok"
    assert _code(_p("activate", strategy="agent-made"), agent, mode="shadow") == (
        "agent_strategy_paper_only"
    )


def test_activate_respects_the_cooldown() -> None:
    recent = {"ema-trend": NOW - timedelta(hours=23)}
    old = {"ema-trend": NOW - timedelta(hours=25)}

    assert _code(_p("activate", strategy="ema-trend"), last_change=recent) == "cooldown"
    assert _code(_p("activate", strategy="ema-trend"), last_change=old) == "ok"


def test_activate_respects_the_daily_quota() -> None:
    assert _code(_p("activate", strategy="ema-trend"), actions_used=5) == "quota"


def test_real_money_activation_needs_evidence() -> None:
    proposal = _p("activate", strategy="ema-trend")

    assert _code(proposal, real_money=True) == "no_evidence"
    assert _code(proposal, real_money=True, evidence_ok={"ema-trend": False}) == "no_evidence"
    assert _code(proposal, real_money=True, evidence_ok={"ema-trend": True}) == "ok"
    assert _code(proposal, real_money=False) == "ok"  # testnet/paper/shadow


# --- pause ----------------------------------------------------------------------------------


def test_pause_only_active_and_never_blocked_by_quota_or_cooldown() -> None:
    busy = {"actions_used": 99, "last_change": {"live-one": NOW}}

    assert _code(_p("pause", strategy="live-one"), **busy) == "ok"
    assert _code(_p("pause", strategy="ema-trend")) == "not_active"


# --- tune -----------------------------------------------------------------------------------


def _tune(params: object, *texts: str, **changes: object) -> str:
    return _code(_p("tune", strategy="ema-trend", params=params), *texts, **changes)


def test_tune_a_signal_number_within_50_percent() -> None:
    verdict = validate_one(_p("tune", strategy="ema-trend", params={"signals.0.fast": 12}),
                           facts(DRAFT))  # fmt: skip

    assert verdict.ok
    assert verdict.params == {"signals.0.fast": 12}
    assert verdict.content is not None
    assert "fast: 12" in verdict.content
    assert verdict.content.endswith("---\n# Playbook\n")


@pytest.mark.parametrize("path", ["leverage", "sides", "symbols", "risk_overrides.max_order_pct",
                                  "decision_mode", "schedule", "timeframe", "venues", "status",
                                  "signals.0.type", "name", "stop.type"])  # fmt: skip
def test_tune_forbidden_fields(path: str) -> None:
    assert _tune({path: 1}) == "forbidden_field"


def test_tune_sizing_may_not_increase() -> None:
    assert _tune({"sizing.pct": Decimal("0.6")}) == "sizing_up"
    assert _tune({"sizing.pct": Decimal("0.4")}) == "ok"


def test_tune_stop_mult_and_pct_may_not_increase() -> None:
    pct = skill("ema-trend", stop="{ type: pct_stop, pct: 2 }")

    assert _tune({"stop.mult": Decimal("2.5")}) == "stop_up"
    assert _tune({"stop.mult": Decimal("1.5")}) == "ok"
    assert _tune({"stop.pct": 3}, pct) == "stop_up"
    assert _tune({"stop.pct": Decimal("1.5")}, pct) == "ok"


def test_tune_change_is_at_most_50_percent() -> None:
    assert _tune({"signals.0.slow": 76}) == "change_too_large"
    assert _tune({"signals.0.slow": 75}) == "ok"
    assert _tune({"signals.0.fast": 9}) == "change_too_large"


def test_tune_at_most_four_paths_and_numbers_only() -> None:
    many = {"signals.0.fast": 21, "signals.0.slow": 51, "stop.period": 15, "stop.mult": 1,
            "sizing.pct": Decimal("0.4")}  # fmt: skip

    assert _tune(many) == "bad_params"
    assert _tune({}) == "bad_params"
    assert _tune({"signals.0.fast": "12"}) == "not_numeric"
    assert _tune({"signals.0.fast": True}) == "not_numeric"
    assert _tune({"signals.0.fast": Decimal("12.5")}) == "not_numeric"
    assert _tune({"signals.3.fast": 12}) == "unknown_path"


def test_tune_result_must_pass_the_strategy_schema() -> None:
    assert _tune({"signals.0.fast": 30, "signals.0.slow": 26}) == "invalid_spec"  # fast >= slow


def test_tune_respects_cooldown_and_quota() -> None:
    assert _tune({"signals.0.fast": 12}, last_change={"ema-trend": NOW}) == "cooldown"
    assert _tune({"signals.0.fast": 12}, actions_used=5) == "quota"


def test_tune_refuses_archived_strategies() -> None:
    archived = skill("ema-trend", status="archived")

    assert _tune({"signals.0.fast": 12}, archived) == "bad_status"


# --- backtest -------------------------------------------------------------------------------


def _bt(**fields: object) -> str:
    return _code(_p("backtest", strategy="ema-trend", **fields))


def test_backtest_rules() -> None:
    assert _bt(mode="run", days=90) == "ok"
    assert _bt(mode="sweep", days=90) == "bad_mode"
    assert _bt(mode="run", days=29) == "bad_days"
    assert _bt(mode="run", days=366) == "bad_days"
    assert _bt(mode="run", days=True) == "bad_days"
    assert _bt(mode="run", days=90, grid=["signals.0.fast=10,20"]) == "bad_grid"
    assert _bt(mode="walkforward", days=90, grid=["signals.0.fast=10,20"]) == "ok"
    too_many = ["signals.0.fast=10,12,14,16", "signals.0.slow=40,50,60,70"]
    assert _bt(mode="walkforward", days=90, grid=too_many) == "bad_grid"
    assert _bt(mode="walkforward", days=90, grid=["rm -rf /"]) == "bad_grid"


def test_backtest_quota_is_separate() -> None:
    proposal = _p("backtest", strategy="ema-trend", mode="run", days=90)

    assert _code(proposal, backtests_used=6) == "backtest_quota"
    assert _code(proposal, actions_used=99) == "ok"


def test_only_one_backtest_per_cycle() -> None:
    """Hanya ada satu slot job backtest: usulan kedua dalam siklus yang sama pasti gagal di
    eksekutor dan dulu ikut menghabiskan kuota harian (siklus pertama di Pi, 13 Nov)."""
    one = _p("backtest", strategy="ema-trend", mode="run", days=90)
    two = _p("backtest", strategy="ema-trend", mode="walkforward", days=120)

    verdicts = validate_all((one, two), facts(skill("ema-trend")))

    assert [v.code for v in verdicts] == ["ok", "one_backtest_per_cycle"]


def test_backtest_refused_while_the_slot_is_busy() -> None:
    proposal = _p("backtest", strategy="ema-trend", mode="run", days=90)

    assert _code(proposal, backtest_busy=True) == "backtest_slot_busy"
    assert _code(proposal, backtest_busy=False) == "ok"


def test_backtest_refused_when_the_profile_has_no_paper_venue() -> None:
    """Mesin backtest butuh venue `paper`; tanpa itu job pasti gagal (Pi, 13 Nov): ditolak di
    sini, bukan diantrekan lalu gagal."""
    proposal = _p("backtest", strategy="ema-trend", mode="run", days=90)

    assert _code(proposal, backtest_available=False) == "backtest_unavailable"


def test_a_backtest_that_just_failed_is_not_retried() -> None:
    """Job yang gagal tidak memakan kuota, jadi pengulangan yang sama dibatasi cooldown."""
    run = _p("backtest", strategy="ema-trend", mode="run", days=90)
    walk = _p("backtest", strategy="ema-trend", mode="walkforward", days=120)
    failed = frozenset({("ema-trend", "run")})

    assert _code(run, backtest_failed=failed) == "backtest_failed_recently"
    assert _code(walk, backtest_failed=failed) == "ok"


# --- mode pengembangan --------------------------------------------------------------------

DEV = AutopilotConfig(enabled=True, dev_mode=True)


def test_dev_mode_drops_quotas_and_cooldowns_off_real_money() -> None:
    """Operator 13 Nov: kuota/jam menghambat pengembangan di testnet."""
    tune = _p("tune", strategy="ema-trend", params={"signals.0.fast": 12})
    backtest = _p("backtest", strategy="ema-trend", mode="run", days=90)
    recent = {"ema-trend": NOW - timedelta(minutes=5)}
    failed = frozenset({("ema-trend", "run")})

    assert _code(tune, config=DEV, actions_used=99, last_change=recent) == "ok"
    assert _code(backtest, config=DEV, backtests_used=99, backtest_failed=failed) == "ok"


def test_dev_mode_never_applies_to_real_money() -> None:
    """Pertahanan berlapis: config uang sungguhan dengan dev_mode sudah ditolak loader."""
    tune = _p("tune", strategy="ema-trend", params={"signals.0.fast": 12})
    backtest = _p("backtest", strategy="ema-trend", mode="run", days=90)

    assert _code(tune, config=DEV, real_money=True, actions_used=99) == "quota"
    assert _code(tune, config=DEV, real_money=True,
                 last_change={"ema-trend": NOW}) == "cooldown"  # fmt: skip
    assert _code(backtest, config=DEV, real_money=True, backtests_used=99) == "backtest_quota"


def test_dev_mode_keeps_the_single_backtest_slot() -> None:
    backtest = _p("backtest", strategy="ema-trend", mode="run", days=90)

    assert _code(backtest, config=DEV, backtest_busy=True) == "backtest_slot_busy"
    assert _code(backtest, config=DEV, backtest_available=False) == "backtest_unavailable"
