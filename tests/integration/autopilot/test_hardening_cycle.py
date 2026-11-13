"""A1 security review (integration): the cycle survives bad rows, refuses files changed since
review, anchors tunes, honours operator vetoes, never self-approves, re-checks health per action,
and honours a tightened config.yaml without a restart."""

import logging
import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest

from taos.autopilot import cycle as cycle_module
from taos.autopilot.preconditions import Health
from taos.config.autopilot_schema import AutopilotConfig
from taos.skills.activation import reviewed
from taos.skills.loader import parse_strategy
from taos.skills.strategy_file import strategy_lock
from tests.integration.autopilot.cycle_env import HEALTHY, Cycle, cycle, reply
from tests.integration.dashboard.actions_env import PROFILE, key

NAME = "ema-trend"
R = "evidence"


@pytest.fixture
def c() -> Iterator[Cycle]:
    with cycle(config_changes={"cooldown_hours": 1, "max_active": 5}) as built:
        yield built


def _file(c: Cycle, name: str = NAME) -> str:
    return (c.rig.paths.skills / name / "SKILL.md").read_text(encoding="utf-8")


def _draft(c: Cycle, name: str) -> None:
    folder = c.rig.paths.skills / name
    folder.mkdir()
    text = _file(c).replace("name: ema-trend", f"name: {name}").replace("active", "draft")
    (folder / "SKILL.md").write_text(text, encoding="utf-8")


def _rows(c: Cycle) -> list[tuple[object, object, object]]:
    return [(d["action"], d["verdict"], d["detail"]) for d in c.decisions()]


def _tune(fast: int) -> str:
    return reply({"action": "tune", "strategy": NAME, "params": {"signals.0.fast": fast},
                  "reason": R})  # fmt: skip


# --- H1 -------------------------------------------------------------------------------------


def test_a_crash_inside_the_cycle_is_a_skip_row_and_a_notice(
    c: Cycle, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: object, **_k: object) -> object:
        raise RuntimeError("corrupt row")

    monkeypatch.setattr(cycle_module, "gather", broken)

    out = c.run(reply({"action": "hold", "reason": R}))

    assert out == "skipped: cycle_error"
    action, verdict, detail = _rows(c)[-1]
    assert (action, verdict) == ("skip", "skipped")
    assert str(detail).startswith("cycle_error: RuntimeError")
    assert c.notices[-1][0] == "errors"


# --- H3 -------------------------------------------------------------------------------------


def test_a_file_changed_after_the_review_is_not_activated(c: Cycle) -> None:
    _draft(c, "other")
    path = c.rig.paths.skills / "other" / "SKILL.md"

    def edit() -> None:
        path.write_text(path.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")

    c.run(reply({"action": "activate", "strategy": "other", "reason": R}), before=edit)

    action, verdict, detail = _rows(c)[0]
    assert (action, verdict) == ("activate", "failed")
    assert str(detail).startswith("changed_since_review")
    assert "status: draft" in path.read_text(encoding="utf-8")


def test_a_file_changed_after_the_review_is_not_tuned(c: Cycle) -> None:
    path = c.rig.paths.skills / NAME / "SKILL.md"

    def edit() -> None:
        path.write_text(path.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")

    c.run(_tune(15), before=edit)

    assert _rows(c)[0][:2] == ("tune", "failed")
    assert "changed_since_review" in str(_rows(c)[0][2])
    assert "fast: 20" in path.read_text(encoding="utf-8")


# --- M1 -------------------------------------------------------------------------------------


def test_first_tune_persists_the_baseline_and_chained_tunes_stay_near_it(c: Cycle) -> None:
    c.run(_tune(28))
    with sqlite3.connect(c.rig.paths.state_db) as conn:
        (content,) = conn.execute("SELECT content FROM autopilot_baselines WHERE strategy = ?",
                                  (NAME,)).fetchone()  # fmt: skip
    assert "fast: 20" in content
    assert "fast: 28" in _file(c)

    c.shift = timedelta(hours=2)
    c.run(_tune(36))  # +28% of 28, but 1.8x the baseline 20

    assert _rows(c)[-1][:2] == ("tune", "rejected")
    assert str(_rows(c)[-1][2]).startswith("outside_baseline")


# --- M4 -------------------------------------------------------------------------------------


def _operator(c: Cycle, action: str, body: dict[str, object], n: int) -> httpx.Response:
    return c.rig.post(action, {"idempotency_key": key(n), **body})


def test_operator_pause_vetoes_until_the_operator_unpauses(c: Cycle) -> None:
    assert _operator(c, "strategy-pause", {"strategy": NAME}, 1).status_code == 200

    c.run(reply({"action": "activate", "strategy": NAME, "reason": R}))
    assert _rows(c)[-1][:2] == ("activate", "rejected")
    assert str(_rows(c)[-1][2]).startswith("operator_veto")

    assert _operator(c, "strategy-unpause", {"strategy": NAME, "confirm": PROFILE},
                     2).status_code == 200  # fmt: skip
    c.shift = timedelta(hours=2)
    c.run(_tune(22))
    assert _rows(c)[-2][:2] == ("tune", "applied")


def test_operator_pause_still_vetoes_a_tune_after_a_hand_edit_back_to_active(c: Cycle) -> None:
    """The veto follows the operator's last status act, not only the `watch` status."""
    assert _operator(c, "strategy-pause", {"strategy": NAME}, 1).status_code == 200
    path = c.rig.paths.skills / NAME / "SKILL.md"
    path.write_text(_file(c).replace("status: watch", "status: active"), encoding="utf-8")

    c.run(_tune(22))

    assert _rows(c)[-1][:2] == ("tune", "rejected")
    assert str(_rows(c)[-1][2]).startswith("operator_veto")


def test_the_autopilot_may_reactivate_what_it_paused_itself(c: Cycle) -> None:
    c.run(reply({"action": "pause", "strategy": NAME, "reason": R}))
    c.shift = timedelta(hours=2)

    c.run(reply({"action": "activate", "strategy": NAME, "reason": R}))

    assert [r[:2] for r in _rows(c)][:2] == [("pause", "applied"), ("activate", "applied")]


def test_status_writes_share_one_lock(c: Cycle) -> None:
    pause = c.rig.web.executors["strategy-pause"]
    lock = strategy_lock(c.rig.paths.skills)
    done = threading.Event()

    def run() -> None:
        from taos.autopilot.executor import IDENTITY, WHO  # noqa: PLC0415
        from taos.webactions.service import Context  # noqa: PLC0415

        pause({"strategy": NAME}, Context(PROFILE, "a-lock", WHO, IDENTITY, None, "autopilot"))
        done.set()

    with lock:
        worker = threading.Thread(target=run)
        worker.start()
        assert not done.wait(0.3)  # blocked while another writer holds the lock
    assert done.wait(5)
    worker.join(5)
    assert "status: watch" in _file(c)


# --- M6 -------------------------------------------------------------------------------------


def test_autopilot_activation_is_never_an_operator_review(c: Cycle) -> None:
    _draft(c, "other")

    c.run(reply({"action": "activate", "strategy": "other", "reason": R}))

    text = _file(c, "other")
    assert "status: active" in text
    path = c.rig.paths.skills / "other" / "SKILL.md"
    assert not reviewed(c.rig.paths.state_db, parse_strategy(text, path))


# --- LOW: health per action, config.yaml tightening ---------------------------------------


def test_kill_switch_between_actions_stops_the_rest(c: Cycle) -> None:
    _draft(c, "other")
    calls = [0]

    def health() -> Health:
        calls[0] += 1
        return HEALTHY if calls[0] <= 2 else replace(HEALTHY, kill_scopes=("global: kill",))

    c.health_fn = health
    c.run(reply({"action": "pause", "strategy": NAME, "reason": R},
                {"action": "activate", "strategy": "other", "reason": R}))  # fmt: skip

    rows = _rows(c)
    assert rows[0][:2] == ("pause", "applied")
    assert rows[1][:2] == ("activate", "skipped")
    assert str(rows[1][2]).startswith("health_changed")
    assert "status: draft" in _file(c, "other")


def test_config_yaml_turned_off_is_honoured_at_the_next_cycle(c: Cycle) -> None:
    c.file_autopilot = AutopilotConfig(enabled=False)

    out = c.run(reply({"action": "pause", "strategy": NAME, "reason": R}))

    assert out.startswith("autopilot is off")
    assert c.model.calls == []
    state = c.store.state()
    assert state is not None
    assert state.state == "off"


def test_tighter_limits_in_config_yaml_apply_without_restart(c: Cycle) -> None:
    _draft(c, "other")
    c.file_autopilot = AutopilotConfig(enabled=True, max_actions_per_day=1)

    c.run(reply({"action": "pause", "strategy": NAME, "reason": R},
                {"action": "activate", "strategy": "other", "reason": R}))  # fmt: skip

    assert [r[:2] for r in _rows(c)][:2] == [("pause", "applied"), ("activate", "rejected")]


def test_halt_text_says_how_to_re_enable_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with cycle(health=replace(HEALTHY, kill_scopes=("global: kill",))) as c:
        with caplog.at_level(logging.WARNING, logger="taos.autopilot"):
            c.run(reply())

        text = c.notices[0][1]
        assert "autopilot.enabled" in text
        assert "restart" in text
        assert any("halted" in r.getMessage() for r in caplog.records)
