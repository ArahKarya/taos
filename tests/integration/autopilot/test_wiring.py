"""A1 (B66): perakitan daemon. Mati di config = tidak ada job; menyala = job `autopilot` yang
membaca fakta runtime sungguhan (kill switch, PnL, budget) dan mencatat biaya LLM."""

import json
from collections.abc import Iterator
from contextlib import ExitStack, closing
from datetime import UTC, datetime

import pytest

from taos.autopilot.store import AutopilotStore
from taos.autopilot_wiring import AutopilotParts, build_autopilot, health_probe, serve_autopilot
from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.journal import db
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, Usage
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.webactions.service import Context
from taos.webactions.store import Outcome
from tests.integration.dashboard.actions_env import STRATEGY
from tests.integration.test_operator import FakeSource

BASE = "risk:\n  allowlist:\n    paper: [BTC/USDT]\n"
ON = BASE + "autopilot:\n  enabled: true\n  interval_minutes: 60\n"
SLOT = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)


def _model() -> ScriptedModelClient:
    text = json.dumps({"actions": [{"action": "hold", "reason": "thin evidence"}],
                       "summary": "hold"})  # fmt: skip
    return ScriptedModelClient([NormalizedResponse(text, (), "stop", Usage(120, 30), "m")])


@pytest.fixture
def env() -> Iterator[tuple[ProfilePaths, ExitStack]]:
    with ExitStack() as stack:
        yield init_profile("demo").paths, stack


def _runtime(paths: ProfilePaths, stack: ExitStack, text: str) -> TradingRuntime:
    paths.config.write_text(text, encoding="utf-8")
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    stack.callback(runtime.close)
    return runtime


def test_disabled_in_config_means_no_job_and_state_off(
    env: tuple[ProfilePaths, ExitStack],
) -> None:
    paths, stack = env
    runtime = _runtime(paths, stack, BASE)
    lines: list[str] = []

    found = serve_autopilot(paths, load_config(paths.config), runtime, stack,
                            write=lines.append, parts=AutopilotParts(model=_model()))  # fmt: skip

    assert found is None
    state = AutopilotStore(paths.state_db, "demo").state()
    assert state is not None
    assert state.state == "off"


def test_enabled_job_runs_a_cycle_with_runtime_facts(env: tuple[ProfilePaths, ExitStack]) -> None:
    paths, stack = env
    runtime = _runtime(paths, stack, ON)
    model = _model()
    config = load_config(paths.config)

    job = build_autopilot(paths, config, runtime, stack, AutopilotParts(model=model))

    assert job is not None
    assert job.name == "autopilot"
    assert job.schedule.text == "60m"
    out = job.run(SLOT)
    # Paper runtime without PnL snapshots: equity cannot be measured -> skipped, no LLM call.
    assert out == "skipped: equity_unknown"
    assert model.calls == []
    runtime.oms.journal.record_pnl("demo", config.equity_allocation, config.equity_allocation)
    out = job.run(SLOT)
    assert out.startswith("1 proposal(s): hold")
    with closing(db.connect(paths.trades_db)) as conn:
        row = conn.execute("SELECT task, session_id, input_tokens FROM llm_costs").fetchone()
    assert row == ("autopilot", "autopilot:demo", 120)


def test_health_probe_reads_the_kill_switch(env: tuple[ProfilePaths, ExitStack]) -> None:
    paths, stack = env
    runtime = _runtime(paths, stack, ON)
    config = load_config(paths.config)
    probe = health_probe(paths, config, runtime, lambda: datetime.now(UTC))

    assert probe().kill_scopes == ()
    with runtime.oms.lock:
        runtime.oms.killswitch.activate(mode="kill", trigger="manual", actor="operator:test")

    assert probe().kill_scopes


def test_without_web_actions_the_u4a_restart_executor_is_used(
    env: tuple[ProfilePaths, ExitStack],
) -> None:
    """Daemon tanpa aksi web: aktivasi autopilot tetap memicu `daemon-restart` dari run.py."""
    paths, stack = env
    runtime = _runtime(paths, stack, ON)
    folder = paths.skills / "ema-trend"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(STRATEGY.replace("status: active", "status: draft"))
    config = load_config(paths.config)
    runtime.oms.journal.record_pnl("demo", config.equity_allocation, config.equity_allocation)
    calls: list[str] = []

    def restart(_params: dict[str, object], ctx: Context) -> Outcome:
        calls.append(str(ctx.who.login))
        return Outcome("done", "restarting", {"exit_code": 75})

    text = json.dumps({"actions": [{"action": "activate", "strategy": "ema-trend",
                                    "reason": "evidence"}], "summary": "go"})  # fmt: skip
    model = ScriptedModelClient([NormalizedResponse(text, (), "stop", Usage(1, 1), "m")])
    parts = AutopilotParts(model=model, restart=restart)
    job = build_autopilot(paths, config, runtime, stack, parts)

    assert job is not None
    out = job.run(SLOT)

    assert "activate ema-trend applied" in out
    assert calls == ["autopilot"]
