"""A1 §2.5: aksi autopilot memakai eksekutor web dengan actor `autopilot` (bukan operator)."""

import sqlite3
from pathlib import Path

from taos.autopilot.executor import AutopilotExecutor
from taos.autopilot.validator import Verdict
from taos.webactions.service import Context, Refused
from taos.webactions.store import ActionStore, Outcome


def _executor(tmp_path: Path, seen: list[Context], *, refuse: bool = False) -> AutopilotExecutor:
    def pause(params: dict[str, object], ctx: Context) -> Outcome:
        seen.append(ctx)
        if refuse:
            raise Refused("not_active", "nope")
        return Outcome("done", "paused", {"strategy": params["strategy"]})

    skills = tmp_path / "skills"
    skills.mkdir()
    store = ActionStore(tmp_path / "state.db")
    return AutopilotExecutor("demo", skills, store, {"strategy-pause": pause})


def test_context_actor_is_autopilot_never_operator(tmp_path: Path) -> None:
    seen: list[Context] = []
    done = _executor(tmp_path, seen).run(Verdict("pause", True, "ok", "", "ema", {}, "why"),
                                         "ap-c1-1")  # fmt: skip

    assert done.verdict == "applied"
    assert seen[0].actor == "autopilot"
    assert not seen[0].actor.startswith("operator")
    assert seen[0].identity.login == "autopilot"
    assert seen[0].reason == "why"
    with sqlite3.connect(tmp_path / "state.db") as conn:
        row = conn.execute("SELECT action, login, source, status FROM ui_actions").fetchone()
    assert row == ("strategy-pause", "autopilot", "autopilot", "done")


def test_executor_refusals_are_failed_attempts_and_audited(tmp_path: Path) -> None:
    """Review L4: an executor refusal was an attempt: `failed` counts toward quota/cooldown."""
    done = _executor(tmp_path, [], refuse=True).run(
        Verdict("pause", True, "ok", "", "ema", {}, "why"), "ap-c1-1"
    )

    assert done.verdict == "failed"
    assert "not_active" in done.detail
    with sqlite3.connect(tmp_path / "state.db") as conn:
        assert conn.execute("SELECT status FROM ui_actions").fetchone() == ("refused",)


def test_unknown_step_is_never_executed(tmp_path: Path) -> None:
    done = _executor(tmp_path, []).run(Verdict("kill", True, "ok", ""), "ap-c1-1")

    assert done.verdict == "rejected"


def test_web_context_keeps_the_operator_actor() -> None:
    from taos.tailnet.whois import TailnetIdentity  # noqa: PLC0415
    from taos.webactions.store import Who  # noqa: PLC0415

    ctx = Context("demo", "a-1", Who("alice", None, None, None),
                  TailnetIdentity("alice", None, None, None, ()), None)  # fmt: skip

    assert ctx.actor == "operator:web:alice"


def test_a_busy_backtest_slot_is_not_a_counted_attempt(tmp_path: Path) -> None:
    """Slot backtest penuh bukan percobaan strategi: `rejected`, tidak menghabiskan kuota."""

    def backtest(params: dict[str, object], ctx: Context) -> Outcome:
        raise Refused("job_running", "a backtest job is already running")

    skills = tmp_path / "skills"
    skills.mkdir()
    store = ActionStore(tmp_path / "state.db")
    executor = AutopilotExecutor("demo", skills, store, {"backtest": backtest})
    verdict = Verdict("backtest", True, "ok", "", "ema", {"mode": "run", "days": 90}, "why")

    done = executor.run(verdict, "ap-c1-1")

    assert done.verdict == "rejected"
    assert "job_running" in done.detail


def test_only_the_backtest_slot_refusal_is_exempt(tmp_path: Path) -> None:
    """Penolakan lain (atau teks bebas yang memuat 'job_running') tetap percobaan `failed`."""

    def backtest(params: dict[str, object], ctx: Context) -> Outcome:
        raise Refused("bad_range", "range: job_running: not really")

    skills = tmp_path / "skills"
    skills.mkdir()
    executor = AutopilotExecutor("demo", skills, ActionStore(tmp_path / "state.db"),
                                 {"backtest": backtest})  # fmt: skip
    verdict = Verdict("backtest", True, "ok", "", "ema", {"mode": "run", "days": 90}, "why")

    assert executor.run(verdict, "ap-c1-1").verdict == "failed"
