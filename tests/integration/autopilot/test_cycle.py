"""A1 §2 + §6: siklus autopilot lewat eksekutor web sungguhan (audit actor `autopilot`)."""

import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from taos.autopilot.preconditions import Health
from taos.journal import db
from taos.journal.db import transaction
from taos.skills.activation import reviewed
from taos.skills.loader import parse_strategy
from tests.integration.autopilot.cycle_env import HEALTHY, Cycle, cycle, reply

NAME = "ema-trend"
R = "evidence"


@pytest.fixture
def c() -> Iterator[Cycle]:
    with cycle() as built:
        yield built


def _file(c: Cycle, name: str = NAME) -> str:
    return (c.rig.paths.skills / name / "SKILL.md").read_text(encoding="utf-8")


def _verdicts(c: Cycle) -> list[tuple[object, object]]:
    return [(d["action"], d["verdict"]) for d in c.decisions()]


def test_tune_goes_through_strategy_versions_and_activation(c: Cycle) -> None:
    out = c.run(reply({"action": "tune", "strategy": NAME, "params": {"signals.0.fast": 15},
                       "reason": R}))  # fmt: skip

    assert "tune ema-trend applied" in out
    text = _file(c)
    assert "fast: 15" in text
    assert text.endswith("---\n# Playbook\n")
    spec = parse_strategy(text, c.rig.paths.skills / NAME / "SKILL.md")
    assert spec.spec.status == "active"
    assert not reviewed(c.rig.paths.state_db, spec)  # review M6: never a self-approval
    assert [(a, login, src, status) for a, login, src, status, _ in c.ui_actions()] == [
        ("strategy-save", "autopilot", "autopilot", "done"),
        ("strategy-activate", "autopilot", "autopilot", "done"),
        ("daemon-restart", "autopilot", "autopilot", "done"),  # versi baru berlaku sesudah restart
    ]
    with sqlite3.connect(c.rig.paths.state_db) as conn:
        kinds = conn.execute("SELECT kind, login FROM strategy_versions WHERE name = ?"
                             " ORDER BY id", (NAME,)).fetchall()  # fmt: skip
    assert ("staged", "autopilot") in kinds
    assert ("activated", "autopilot") in kinds
    assert _verdicts(c) == [("tune", "applied"), ("restart", "applied")]
    assert c.notices[0][0] == "trades"


def test_pause_uses_the_status_executor(c: Cycle) -> None:
    c.run(reply({"action": "pause", "strategy": NAME, "reason": R}))

    assert "status: watch" in _file(c)
    assert c.ui_actions()[0][:4] == ("strategy-pause", "autopilot", "autopilot", "done")


def _draft(c: Cycle, name: str) -> Path:
    draft = _file(c).replace("name: ema-trend", f"name: {name}").replace("active", "draft")
    folder = c.rig.paths.skills / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(draft, encoding="utf-8")
    return folder


def test_activate_a_draft_does_not_pin_an_operator_review(c: Cycle) -> None:
    folder = _draft(c, "other")

    c.run(reply({"action": "activate", "strategy": "other", "reason": R}))

    text = _file(c, "other")
    assert "status: active" in text
    assert not reviewed(c.rig.paths.state_db, parse_strategy(text, folder / "SKILL.md"))


def test_activation_with_failing_overfit_evidence_is_advisory_on_paper(c: Cycle) -> None:
    """Profil paper: gerbang overfitting tidak memblokir, tetapi kodenya masuk jurnal keputusan."""
    _draft(c, "other")
    c.seed_overfit()
    with closing(db.open_database(c.rig.paths.state_db, "state")) as conn, transaction(conn):
        conn.execute("UPDATE backtest_jobs SET result = REPLACE(result, '0.9900', '0.5000')")

    c.run(reply({"action": "activate", "strategy": "other", "reason": R}))

    assert "status: active" in _file(c, "other")
    [decision] = [d for d in c.decisions() if d["action"] == "activate"]
    assert decision["verdict"] == "applied"
    assert str(decision["detail"]).startswith("overfit_dsr_low: advisory")


def test_backtest_uses_the_web_job_runner(c: Cycle) -> None:
    c.run(reply({"action": "backtest", "strategy": NAME, "mode": "walkforward", "days": 90,
                 "grid": ["signals.0.fast=10,20"], "reason": R}))  # fmt: skip

    deadline = time.monotonic() + 10  # anak di-spawn oleh thread job, sesudah aksi diterima
    while not c.rig.spawner.argv and time.monotonic() < deadline:
        time.sleep(0.01)
    argv = c.rig.spawner.argv[0]
    assert argv[argv.index("backtest") + 1] == "walkforward"
    assert argv[argv.index("--train") + 1] == "45d"
    assert "signals.0.fast=10,20" in argv
    assert c.ui_actions()[0][3] == "accepted"
    assert _verdicts(c) == [("backtest", "applied")]
    for child in c.rig.spawner.children:
        child.release.set()


def test_rejected_actions_change_nothing_and_are_reported(c: Cycle) -> None:
    before = _file(c)

    c.run(reply({"action": "tune", "strategy": NAME, "params": {"sizing.pct": 1}, "reason": R},
                {"action": "kill", "reason": R}, {"action": "hold", "reason": R}))  # fmt: skip

    assert _file(c) == before
    assert c.ui_actions() == []
    assert _verdicts(c) == [("tune", "rejected"), ("kill", "rejected"), ("hold", "skipped")]
    assert "sizing_up" in str(c.decisions()[0]["detail"])
    assert c.notices
    assert c.notices[0][0] == "trades"


def test_hold_only_is_silent(c: Cycle) -> None:
    c.run(reply({"action": "hold", "reason": R}))

    assert c.notices == []


def test_malformed_model_output_means_no_actions(c: Cycle) -> None:
    before = _file(c)

    out = c.run('{"actions": [{"action": "pause", "strategy": "ema-trend", "reason": "x"}]}')

    assert out == "no actions: invalid model output"
    assert _file(c) == before
    assert c.ui_actions() == []
    assert _verdicts(c) == [("invalid_output", "rejected")]


@pytest.mark.parametrize(
    "health",
    [replace(HEALTHY, kill_scopes=("global: kill",)),
     replace(HEALTHY, reconciliation=(("binance", "error"),)),
     replace(HEALTHY, daily_loss_pct=HEALTHY.daily_loss_pct + 2),  # type: ignore[operator]
     replace(HEALTHY, drawdown_pct=HEALTHY.drawdown_pct + 6)],  # type: ignore[operator]
)  # fmt: skip
def test_health_failure_halts_notifies_and_audits(health: Health) -> None:
    with cycle(health=health) as c:
        out = c.run(reply({"action": "pause", "strategy": NAME, "reason": R}))

        assert out.startswith("halted")
        state = c.store.state()
        assert state is not None
        assert state.state == "halted"
        assert c.model.calls == []  # no LLM call when the profile is unhealthy
        assert c.notices[0][0] == "errors"
        assert "halted" in c.notices[0][1]
        assert _verdicts(c) == [("halt", "applied")]
        assert [r[0] for r in c.ui_actions()] == ["autopilot-halt"]
        assert c.run(reply()).startswith("autopilot is halted")


def test_skip_conditions_record_and_do_not_call_the_model() -> None:
    with cycle(health=replace(HEALTHY, budget_reason="LLM budget used up")) as c:
        out = c.run(reply({"action": "hold", "reason": R}))

        assert out == "skipped: llm_budget"
        assert c.model.calls == []
        state = c.store.state()
        assert state is not None
        assert state.state == "on"


def test_turning_off_mid_cycle_stops_the_remaining_actions(c: Cycle) -> None:
    before = _file(c)

    c.run(reply({"action": "pause", "strategy": NAME, "reason": R}),
          before=lambda: c.store.set_state("off", "operator"))  # fmt: skip

    assert _file(c) == before
    assert _verdicts(c) == [("pause", "skipped")]


def test_quota_spans_cycles() -> None:
    with cycle(config_changes={"max_actions_per_day": 1}) as c:
        _draft(c, "other")
        c.run(reply({"action": "pause", "strategy": NAME, "reason": R}))
        c.run(reply({"action": "activate", "strategy": "other", "reason": R}))

        assert _verdicts(c) == [("pause", "applied"), ("activate", "rejected")]
        assert "quota" in str(c.decisions()[1]["detail"])
