"""U5 (B63): checklist = kriteria `taos.promote.assess` + gerbang web; `unknown` memblokir."""

from dataclasses import replace
from datetime import datetime

import pytest

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.doctor_types import CheckResult
from taos.promotion.checklist import Probes, Request, evaluate
from tests.integration.dashboard.u5_env import NOW, PAPER, PROFILE, SHADOW, _profile, seed_shadow

OK = CheckResult("dashboard:privsep", "ok", "fine")


def _probes(**changes: object) -> Probes:
    base = Probes(
        running_mode="shadow", kill_scopes=lambda: (),
        reconciliation=lambda _v: ("ok", NOW), pending_fees=lambda _v: 0, privsep=lambda: OK,
    )  # fmt: skip
    return replace(base, **changes)  # type: ignore[arg-type]


@pytest.fixture
def shadow() -> None:
    seed_shadow(_profile(SHADOW))


def _status(probes: Probes) -> dict[str, str]:
    found = evaluate(PROFILE, Request(PAPER), probes, NOW)
    return {i.id: i.status for i in found.items}


@pytest.mark.usefixtures("shadow")
def test_all_pass_with_healthy_probes() -> None:
    checklist = evaluate(PROFILE, Request(PAPER), _probes(), NOW)

    assert checklist.ready, [i for i in checklist.items if i.status != "pass"]
    assert checklist.refusal() is None
    assert [i.source for i in checklist.items][:3] == ["cli", "cli", "cli"]


@pytest.mark.usefixtures("shadow")
def test_a_failing_probe_is_unknown_and_blocks() -> None:
    def broken(_venue: str) -> tuple[str, datetime] | None:
        raise OSError("db locked")

    checklist = evaluate(PROFILE, Request(PAPER), _probes(reconciliation=broken), NOW)

    assert {i.id: i.status for i in checklist.items}["reconciliation_healthy"] == "unknown"
    assert not checklist.ready
    assert checklist.refusal() is not None
    assert checklist.refusal()[0] == "reconciliation_unhealthy"  # type: ignore[index]


@pytest.mark.usefixtures("shadow")
def test_unknown_running_mode_blocks() -> None:
    assert _status(_probes(running_mode=None))["no_restart_pending"] == "unknown"


@pytest.mark.usefixtures("shadow")
def test_gate_order_puts_safety_first() -> None:
    probes = _probes(kill_scopes=lambda: ("global: kill",), pending_fees=lambda _v: 3,
                     running_mode="live_micro")  # fmt: skip
    checklist = evaluate(PROFILE, Request(PAPER), probes, NOW)

    assert checklist.refusal()[0] == "kill_switch_active"  # type: ignore[index]
    assert {"kill_switch_off", "no_pending_tx_fees", "no_restart_pending"} <= set(
        checklist.blocked_by
    )


@pytest.mark.usefixtures("shadow")
def test_doctor_fail_for_the_target_mode_blocks() -> None:
    def doctor(_paths: ProfilePaths, config: TaosConfig) -> tuple[CheckResult, ...]:
        assert config.mode == "live_micro"  # dinilai untuk mode TARGET
        return (CheckResult("secrets", "fail", "missing: BINANCE_API_KEY"),
                CheckResult("llm_pricing", "warn", "no pricing"))  # fmt: skip

    checklist = evaluate(PROFILE, Request(PAPER), _probes(doctor=doctor), NOW)
    status = {i.id: i.status for i in checklist.items}

    assert status["doctor:secrets"] == "fail"
    assert status["doctor:llm_pricing"] == "pass"
    assert "doctor llm_pricing: no pricing" in checklist.warnings
    assert checklist.refusal()[0] == "not_ready"  # type: ignore[index]


def test_real_doctor_reports_missing_live_keys() -> None:
    paths = _profile(SHADOW)
    seed_shadow(paths)
    paths.env.write_text("", encoding="utf-8")

    assert _status(_probes())["doctor:secrets"] == "fail"
