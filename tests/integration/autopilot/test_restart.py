"""A1: perubahan autopilot yang butuh restart berlaku tanpa operator (satu restart terkendali).

Restart memakai eksekutor `daemon-restart` U4a yang sama dengan web (exit 75, systemd), dengan kait
exit test (`request_restart`) seperti test restart U4a. Pagar: satu per siklus, tidak saat kill
switch/panic, tidak bila autopilot sudah meminta restart < 30 menit lalu, dan sesudah restart tidak
ada siklus segera (slot tercatat di ledger penjadwal).
"""

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta

import pytest

from taos.autopilot.cycle import run_cycle
from taos.autopilot.preconditions import Health
from taos.autopilot.view import JOB_NAME
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job, Scheduler
from tests.integration.autopilot.cycle_env import HEALTHY, SLOT, Cycle, cycle, reply

NAME = "ema-trend"
R = "evidence"


@pytest.fixture
def c() -> Iterator[Cycle]:
    with cycle() as built:
        yield built


def _draft(c: Cycle, name: str) -> None:
    text = (c.rig.paths.skills / NAME / "SKILL.md").read_text(encoding="utf-8")
    folder = c.rig.paths.skills / name
    folder.mkdir()
    draft = text.replace("name: ema-trend", f"name: {name}").replace("active", "draft")
    (folder / "SKILL.md").write_text(draft, encoding="utf-8")


def _activate(name: str) -> str:
    return reply({"action": "activate", "strategy": name, "reason": R})


def _verdicts(c: Cycle) -> list[tuple[object, object]]:
    return [(d["action"], d["verdict"]) for d in c.decisions()]


def _restart_audit(c: Cycle) -> list[tuple[object, ...]]:
    return [r for r in c.ui_actions() if r[0] == "daemon-restart"]


def test_applied_activate_requests_one_restart_after_the_decisions(c: Cycle) -> None:
    _draft(c, "other")

    out = c.run(_activate("other"))

    assert c.restarted.wait(5)
    assert c.restarts == ["restart"]
    assert "restart" in out
    assert _verdicts(c) == [("activate", "applied"), ("restart", "applied")]
    assert _restart_audit(c) == [("daemon-restart", "autopilot", "autopilot", "done", "restarting")]
    with sqlite3.connect(c.rig.paths.state_db) as conn:
        rows = conn.execute("SELECT kind, login FROM settings_changes WHERE kind ="
                            " 'daemon_restart'").fetchall()  # fmt: skip
    assert rows == [("daemon_restart", "autopilot")]
    assert "restart" in c.notices[-1][1].lower()


def test_tune_that_activates_a_version_restarts(c: Cycle) -> None:
    c.run(reply({"action": "tune", "strategy": NAME, "params": {"signals.0.fast": 15},
                 "reason": R}))  # fmt: skip

    assert c.restarted.wait(5)
    assert _verdicts(c) == [("tune", "applied"), ("restart", "applied")]


def test_two_activations_still_restart_once() -> None:
    with cycle(config_changes={"max_active": 3}) as c:
        _draft(c, "one")
        _draft(c, "two")

        c.run(reply({"action": "activate", "strategy": "one", "reason": R},
                    {"action": "activate", "strategy": "two", "reason": R}))  # fmt: skip

        assert c.restarted.wait(5)
        assert [v for v in _verdicts(c) if v[0] == "restart"] == [("restart", "applied")]
        assert len(_restart_audit(c)) == 1


def test_pause_takes_effect_live_and_needs_no_restart(c: Cycle) -> None:
    c.run(reply({"action": "pause", "strategy": NAME, "reason": R}))

    assert _verdicts(c) == [("pause", "applied")]
    assert _restart_audit(c) == []


def test_rejected_or_hold_only_never_restarts(c: Cycle) -> None:
    c.run(reply({"action": "activate", "strategy": "missing", "reason": R},
                {"action": "hold", "reason": R}))  # fmt: skip

    assert _verdicts(c) == [("activate", "rejected"), ("hold", "skipped")]
    assert _restart_audit(c) == []
    assert c.restarts == []


def test_second_restart_within_30_minutes_is_refused(c: Cycle) -> None:
    _draft(c, "one")
    _draft(c, "two")
    c.run(_activate("one"))
    assert c.restarted.wait(5)

    c.run(_activate("two"))

    restarts = [d for d in c.decisions() if d["action"] == "restart"]
    assert [d["verdict"] for d in restarts] == ["applied", "skipped"]
    assert "cooldown" in str(restarts[1]["detail"])
    assert len(_restart_audit(c)) == 1
    assert c.restarts == ["restart"]


def test_the_30_minute_window_is_persisted_and_expires() -> None:
    with cycle(config_changes={"max_active": 5}) as c:
        for name in ("one", "two", "three"):
            _draft(c, name)
        c.run(_activate("one"))
        assert c.restarted.wait(5)

        c.shift = timedelta(minutes=29)
        c.run(_activate("two"))
        assert len(_restart_audit(c)) == 1

        c.shift = timedelta(minutes=31)
        c.run(_activate("three"))
        assert len(_restart_audit(c)) == 2
        assert [d["verdict"] for d in c.decisions() if d["action"] == "restart"] == [
            "applied", "skipped", "applied"]  # fmt: skip


def test_kill_switch_at_restart_time_blocks_the_restart(c: Cycle) -> None:
    _draft(c, "other")
    killed = replace(HEALTHY, kill_scopes=("global: panic",))
    calls = [0]

    def health() -> Health:  # cycle gate, before the activation, then the restart check
        calls[0] += 1
        return HEALTHY if calls[0] <= 2 else killed

    c.health_fn = health
    c.run(_activate("other"))

    restart = [d for d in c.decisions() if d["action"] == "restart"]
    assert [d["verdict"] for d in restart] == ["skipped"]
    assert "kill_switch" in str(restart[0]["detail"])
    assert _restart_audit(c) == []


def test_unsupervised_daemon_records_a_rejected_restart() -> None:
    with cycle(environ={}) as c:
        _draft(c, "other")

        c.run(_activate("other"))

        restart = [d for d in c.decisions() if d["action"] == "restart"]
        assert [d["verdict"] for d in restart] == ["rejected"]
        assert "not_supervised" in str(restart[0]["detail"])
        assert c.restarts == []


def test_after_the_restart_no_cycle_runs_until_the_next_interval(c: Cycle) -> None:
    _draft(c, "other")
    c.seed_overfit()
    deps = c.deps(_activate("other"), _activate("other"))
    job = Job(JOB_NAME, Schedule.parse("360m"), lambda slot: run_cycle(deps, slot))
    now = [SLOT]

    def run_now(target: object, _name: str) -> None:
        target()  # type: ignore[operator]

    first = Scheduler(c.rig.paths.state_db, [job], clock=lambda: now[0], spawn=run_now)
    due = Schedule.parse("360m").next_after(SLOT)
    assert due is not None
    now[0] = due
    first.tick()
    first.close()
    assert c.restarted.wait(5)
    assert len(deps.model.calls) == 1  # type: ignore[attr-defined]

    now[0] = due + timedelta(minutes=1)  # daemon baru (systemd) dengan ledger yang sama
    second = Scheduler(c.rig.paths.state_db, [job], clock=lambda: now[0], spawn=run_now)
    second.tick()
    second.close()

    assert len(deps.model.calls) == 1  # type: ignore[attr-defined]
    assert [v for v in _verdicts(c) if v[0] == "activate"] == [("activate", "applied")]
