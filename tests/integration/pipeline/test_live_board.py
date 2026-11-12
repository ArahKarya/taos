"""Papan pipeline di shadow/live (B57): pekerja tanpa jalur ke pasar, budget bagian papan,
kill switch menghentikan klaim, dan `--inline` tanpa runtime maupun lock profil."""

import threading
from collections.abc import Iterator
from contextlib import ExitStack, closing
from datetime import timedelta
from decimal import Decimal

import pytest

from taos.board_scope import BoardMarket, BoardScope, live_board_build, scope_runner
from taos.config.loader import load_config
from taos.config.profile import ProfilePaths
from taos.journal import db
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import LlmResult, Message, ToolSpec
from taos.llm_budget import budget_exhausted
from taos.oms.costs import LlmCostLedger
from taos.pipeline.analyst import AnalystBriefHandler
from taos.pipeline.inline import InlineOptions, run_inline
from taos.pipeline.jobs import enqueue_pipeline
from taos.pipeline.queries import recent_runs, run_tasks
from taos.pipeline.runner import BoardRunner
from taos.risk.killswitch import KillSwitchStore
from taos.runtime import TradingRuntime, profile_lock, running_pid
from taos.tools.registry import ToolRegistry
from tests.integration.pipeline.live_helpers import (
    LLM_KEY,
    VENUE_SECRETS,
    Source,
    forbidden_reach,
    live_profile,
    live_runtime,
)
from tests.integration.pipeline.test_runner import BRIEF, say
from tests.integration.venues.fake_binance import FakeBinance

FAST = InlineOptions(wait=timedelta(minutes=5), poll_s=0)
OPT_IN = "  inline_live: true\n"
TRADE_TOOLS = {"propose_order", "cancel_order", "close_position", "delegate", "memory_add",
               "memory_replace", "memory_remove", "skill_draft", "get_balances",
               "get_positions", "get_open_orders"}  # fmt: skip


class _Lines(list[str]):
    def __call__(self, line: str) -> None:
        self.append(line)

    @property
    def text(self) -> str:
        return "\n".join(self)


class _Probe:
    """Model berskrip yang mencatat apakah lock profil dipegang saat dipanggil."""

    def __init__(self, paths: ProfilePaths, inner: ScriptedModelClient) -> None:
        self.paths, self.inner, self.lock_holders = paths, inner, list[int | None]()

    def complete(self, *, system: str, messages: tuple[Message, ...],
                 tools: tuple[ToolSpec, ...] = (), model: str | None = None,
                 max_tokens: int | None = None) -> LlmResult:  # fmt: skip
        self.lock_holders.append(running_pid(self.paths))
        return self.inner.complete(system=system, messages=messages, tools=tools, model=model,
                                   max_tokens=max_tokens)  # fmt: skip


def _model() -> ScriptedModelClient:
    return ScriptedModelClient([say(BRIEF), say(BRIEF), say("BTC flat: watch only.")])


def _runs(paths: ProfilePaths) -> list[str]:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        return [r.id for r in recent_runs(conn, 50)]


def _intents(paths: ProfilePaths) -> int:
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0])


def _spend(paths: ProfilePaths, usd: str, session: str = "agent") -> None:
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        LlmCostLedger(conn, lock=threading.RLock()).record(
            session_id=session, model="m", task="t", input_tokens=1, output_tokens=1,
            cost_usd=Decimal(usd), priced=True,
        )  # fmt: skip


def _kill(paths: ProfilePaths) -> None:
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        KillSwitchStore(conn).activate(mode="kill", trigger="operator", actor="operator:test")


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    live_profile("live_micro")
    rt = live_runtime()
    try:
        yield rt
    finally:
        rt.close()


@pytest.fixture
def daemon_board(runtime: TradingRuntime) -> Iterator[BoardRunner]:
    """Runner papan seperti yang dirakit `taos run` di live_micro (tanpa start)."""
    with ExitStack() as stack:
        build = live_board_build(runtime.paths, runtime.config, runtime, stack, model=_model())
        runner = build()
        stack.callback(runner.close)
        yield runner


# --- isolasi pekerja (B49 di live) ------------------------------------------------------------


def test_live_board_workers_cannot_reach_oms_risk_venue_or_venue_keys(
    runtime: TradingRuntime, daemon_board: BoardRunner
) -> None:
    found = forbidden_reach(daemon_board, extra=(FakeBinance,))

    assert found == []
    assert runtime.config.mode == "live_micro"


def test_live_board_tool_registry_is_market_and_research_only(daemon_board: BoardRunner) -> None:
    handlers = daemon_board._handlers.by_kind  # pyright: ignore[reportPrivateUsage]
    analyst = handlers["analyst_brief"]
    assert isinstance(analyst, AnalystBriefHandler)
    registry = ToolRegistry()
    for registrar in analyst.delegator._registrars.values():  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
        registrar(registry)

    assert registry.toolsets() <= {"market", "research"}
    names = {name for name in TRADE_TOOLS if registry.get(name) is not None}
    assert names == set()


def test_inline_live_workers_are_isolated_too() -> None:
    paths = live_profile("live_micro", OPT_IN)
    config = load_config(paths.config)
    scope = BoardScope.open(paths, venue="binance", symbols=("BTC/USDT",),
                            market=BoardMarket(Source()))  # fmt: skip
    runner = scope_runner(paths, config, scope, _model())
    try:
        assert forbidden_reach(runner) == []
    finally:
        runner.close()
        scope.close()


# --- budget: bagian papan dari budget harian yang sama -----------------------------------------


def test_board_stops_claiming_llm_work_at_its_share_of_the_daily_budget(
    runtime: TradingRuntime, daemon_board: BoardRunner
) -> None:
    # research_budget_usd bawaan 20 USD; bagian papan bawaan 0.5 → papan berhenti di 10 USD.
    _spend(runtime.paths, "10")

    reason = daemon_board.budget()
    assert reason is not None
    assert "board" in reason
    assert budget_exhausted(runtime.oms, runtime.config) is None  # agent trading masih punya budget


def test_board_budget_counts_its_own_spend_with_the_profile(
    runtime: TradingRuntime, daemon_board: BoardRunner
) -> None:
    _spend(runtime.paths, "9.99", session="pipeline")
    assert daemon_board.budget() is None

    _spend(runtime.paths, "0.01", session="pipeline")
    assert daemon_board.budget() is not None


def test_board_share_is_configurable(runtime: TradingRuntime) -> None:
    config = runtime.config.model_copy(
        update={"pipeline": runtime.config.pipeline.model_copy(
            update={"live_budget_share": Decimal("0.25")})}
    )  # fmt: skip
    _spend(runtime.paths, "5")
    with ExitStack() as stack:
        runner = live_board_build(runtime.paths, config, runtime, stack, model=_model())()
        stack.callback(runner.close)
        assert runner.budget() is not None


# --- kill switch -----------------------------------------------------------------------------


def test_kill_switch_stops_the_board_claiming_anything(
    runtime: TradingRuntime, daemon_board: BoardRunner
) -> None:
    run_id = enqueue_pipeline(runtime.paths, "scan-brief", "test:kill")
    _kill(runtime.paths)

    assert daemon_board.step() == 0  # bahkan market_scan (tanpa LLM) tidak diklaim
    assert daemon_board.pause_reason() is not None
    with closing(db.open_database(runtime.paths.state_db, "state")) as conn:
        assert {t.status for t in run_tasks(conn, str(run_id)) if t.key == "scan"} == {"ready"}


# --- `taos board run --inline` di shadow/live -------------------------------------------------


def test_inline_live_is_refused_unless_opted_in() -> None:
    paths = live_profile("shadow")
    out = _Lines()

    code = run_inline(paths, load_config(paths.config), "scan-brief", out, source=Source())

    assert code == 1
    assert "pipeline.inline_live" in out.text
    assert _runs(paths) == []


def test_inline_live_runs_without_runtime_or_the_profile_lock() -> None:
    paths = live_profile("shadow", OPT_IN)
    model = _Probe(paths, _model())
    out = _Lines()

    code = run_inline(paths, load_config(paths.config), "scan-brief", out, source=Source(),
                      model=model, options=FAST)  # fmt: skip

    assert code == 0, out.text
    assert "USULAN, BUKAN ORDER" in out.text
    assert model.lock_holders
    assert set(model.lock_holders) == {None}
    assert _intents(paths) == 0
    prompts = repr(model.inner.calls)
    assert not [s for s in (*VENUE_SECRETS, LLM_KEY) if s in prompts]


def test_inline_live_is_refused_while_the_daemon_runs() -> None:
    paths = live_profile("live_micro", OPT_IN)
    out = _Lines()
    with profile_lock(paths):
        code = run_inline(paths, load_config(paths.config), "scan-brief", out, source=Source())

    assert code == 1
    assert "daemon" in out.text
    assert _runs(paths) == []


def test_inline_live_stops_when_the_kill_switch_is_on() -> None:
    paths = live_profile("shadow", OPT_IN)
    _kill(paths)
    out = _Lines()

    code = run_inline(paths, load_config(paths.config), "scan-brief", out, source=Source(),
                      model=_model(), options=FAST)  # fmt: skip

    assert code == 1
    assert "kill switch" in out.text


def test_full_live_mode_inline_is_refused() -> None:
    paths = live_profile("shadow", OPT_IN)
    config = load_config(paths.config).model_copy(update={"mode": "live"})
    out = _Lines()

    assert run_inline(paths, config, "scan-brief", out, source=Source()) == 1
    assert _runs(paths) == []


def test_inline_live_board_spend_lands_in_the_profile_ledger() -> None:
    paths = live_profile("shadow", OPT_IN)
    run_inline(paths, load_config(paths.config), "scan-brief", _Lines(), source=Source(),
               model=_model(), options=FAST)  # fmt: skip
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        sessions = {r[0] for r in conn.execute("SELECT session_id FROM llm_costs")}
    assert "pipeline" in sessions  # ledger harian yang sama dengan agent trading
