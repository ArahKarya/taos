"""BoardRunner di daemon: isolasi toolset, budget habis = menunggu, notifikasi usulan sekali."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from datetime import timedelta
from typing import cast

import pytest

from taos.agents.delegate import Delegator
from taos.config.profile import init_profile
from taos.journal import db
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import Message, NormalizedResponse, ToolCall, ToolSpec, Usage
from taos.pipeline.analyst import AnalystBriefHandler
from taos.pipeline.board import Board
from taos.pipeline.handlers import HandlerError, Handlers, TaskFailed
from taos.pipeline.model import Claim, TaskSpec
from taos.pipeline.notify import queue_in_transaction
from taos.pipeline.queries import get_run, run_tasks
from taos.pipeline.runner import BoardRunner, execute
from taos.pipeline.template import BUILTIN, expand, parse_template
from taos.pipeline.wiring import board_handlers, build_runner, proposal_notifier
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.tools.builtin.market import register_market_tools
from taos.tools.builtin.trade import register_trade_tools
from taos.tools.builtin.trading_context import TradingContext
from tests.integration.test_operator import FakeSource

OPERATOR = 42
BRIEF = (
    '{"domain": "technical_scanner", "bias": "neutral", "score": 0.1, "confidence": 0.5,'
    ' "one_line_summary": "BTC flat", "red_flags": []}'
)
CONFIG = (
    "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
    f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n"
)


def say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


def call(name: str, **args: object) -> NormalizedResponse:
    return NormalizedResponse("", (ToolCall("c1", name, args),), "tool_calls", Usage(1, 1), "m")


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


def _inline(target: Callable[[], None], _name: str) -> object:
    target()
    return None


Budget = Callable[[], str | None]


def _runner(rt: TradingRuntime, handlers: Handlers, budget: Budget) -> BoardRunner:
    return BoardRunner(
        rt.paths.state_db, handlers, lease=timedelta(minutes=10), budget=budget,
        hook=proposal_notifier(rt.config), spawn=_inline,
    )  # fmt: skip


def _drain(runner: BoardRunner, rounds: int = 10) -> None:
    for _ in range(rounds):
        if runner.step() == 0:
            return


def _outbox(rt: TradingRuntime) -> list[str]:
    with closing(db.open_database(rt.paths.state_db, "state")) as conn:
        return [str(r[0]) for r in conn.execute("SELECT text FROM notify_outbox ORDER BY id")]


def _intents(rt: TradingRuntime) -> int:
    conn = rt.oms.journal.connection
    return int(conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0])


def _enqueue(rt: TradingRuntime, analysts: int = 1) -> str:
    raw = dict(BUILTIN["scan-brief"])
    tasks = list(cast("list[dict[str, object]]", raw["tasks"]))
    raw["tasks"] = [tasks[0], *tasks[1 : 1 + analysts], {**tasks[-1], "after": ["ta1"]}]
    board = Board.open(rt.paths.state_db)
    try:
        run_id = board.create_run("scan-brief", expand(parse_template(raw)), trigger="cli:t")
    finally:
        board.close()
    assert run_id is not None
    return run_id


# --- isolasi toolset (B49) -----------------------------------------------------------------


def test_board_worker_cannot_reach_trade_toolset(runtime: TradingRuntime) -> None:
    """Analis papan yang diminta model memanggil propose_order: tool tidak ada, tidak ada order."""
    model = ScriptedModelClient([
        call("propose_order", symbol="BTC/USDT", side="buy", type="market", qty="0.1"),
        say(BRIEF),
        say("BTC flat: no action."),
    ])  # fmt: skip
    handlers = Handlers.of(*board_handlers(runtime.paths, runtime.config, runtime, model))
    run_id = _enqueue(runtime)

    _drain(_runner(runtime, handlers, budget=lambda: None))

    assert _intents(runtime) == 0
    messages = [m for c in model.calls for m in cast("tuple[Message, ...]", c["messages"])]
    tool_results = [m for m in messages if m.role == "tool"]
    assert tool_results
    assert all(m.is_error for m in tool_results)
    offered = {t.name for c in model.calls for t in cast("tuple[ToolSpec, ...]", c["tools"])}
    assert "propose_order" not in offered
    assert not offered & {"delegate", "memory_write", "cancel_order"}
    run = get_run(Board.open(runtime.paths.state_db).connection, run_id)
    assert run is not None
    assert run.status == "done"


def test_delegator_with_trade_toolset_is_refused(runtime: TradingRuntime) -> None:
    ctx = TradingContext(oms=runtime.oms, market=runtime.market, venue="paper",
                         symbols=("BTC/USDT",))  # fmt: skip
    leaky = Delegator(
        state_db=runtime.paths.state_db, profile="demo", model_name="m",
        model=ScriptedModelClient([]), symbols=("BTC/USDT",),
        registrars={"market": lambda r: register_market_tools(r, ctx),
                    "trade": lambda r: register_trade_tools(r, ctx)},
    )  # fmt: skip

    with pytest.raises(HandlerError, match="trade"):
        AnalystBriefHandler(leaky)


def test_handler_declaring_forbidden_toolset_is_refused() -> None:
    class Rogue:
        kind = "rogue"
        uses_llm = False
        toolsets = ("market", "trade")

        def run(self, claim: Claim) -> Mapping[str, object]:
            return {}

    with pytest.raises(HandlerError, match="trade"):
        Handlers.of(Rogue())


def test_built_in_handlers_never_declare_forbidden_toolsets(runtime: TradingRuntime) -> None:
    handlers = board_handlers(runtime.paths, runtime.config, runtime, ScriptedModelClient([]))

    assert {h.kind for h in handlers} == {"market_scan", "analyst_brief", "synthesis"}
    assert {t for h in handlers for t in h.toolsets} <= {"market", "research"}


# --- budget habis = menunggu ---------------------------------------------------------------


def test_exhausted_budget_leaves_llm_tasks_waiting(runtime: TradingRuntime) -> None:
    model = ScriptedModelClient([say(BRIEF), say("Proposal: watch BTC.")])
    handlers = Handlers.of(*board_handlers(runtime.paths, runtime.config, runtime, model))
    run_id = _enqueue(runtime)
    reason: list[str | None] = ["LLM budget for today is used up"]
    runner = _runner(runtime, handlers, budget=lambda: reason[0])

    for _ in range(5):
        runner.step()

    board = Board.open(runtime.paths.state_db)
    states = {t.key: (t.status, t.attempts) for t in run_tasks(board.connection, run_id)}
    assert states == {"scan": ("done", 1), "ta1": ("ready", 0), "final": ("pending", 0)}
    assert model.calls == []

    reason[0] = None
    _drain(runner)
    run = get_run(board.connection, run_id)
    assert run is not None
    assert run.status == "done"
    board.close()


# --- notifikasi dan hasil ------------------------------------------------------------------


def test_synthesis_proposal_is_notified_once_and_labelled(runtime: TradingRuntime) -> None:
    model = ScriptedModelClient([say(BRIEF), say("BTC flat: watch, no action.")])
    handlers = Handlers.of(*board_handlers(runtime.paths, runtime.config, runtime, model))
    _enqueue(runtime)

    _drain(_runner(runtime, handlers, budget=lambda: None))

    (text,) = _outbox(runtime)
    assert "USULAN, BUKAN ORDER" in text
    assert "BTC flat: watch, no action." in text
    with closing(db.open_database(runtime.paths.state_db, "state")) as conn:
        task_id = str(conn.execute(
            "SELECT id FROM pipeline_tasks WHERE kind = 'synthesis'"
        ).fetchone()[0])  # fmt: skip
        assert not queue_in_transaction(conn, task_id, (OPERATOR,), "again")
    assert len(_outbox(runtime)) == 1


def test_no_notification_below_trades_level(runtime: TradingRuntime) -> None:
    runtime.paths.config.write_text(CONFIG + "    notify_level: errors\n", encoding="utf-8")
    from taos.config.loader import load_config  # noqa: PLC0415

    config = load_config(runtime.paths.config)
    model = ScriptedModelClient([say(BRIEF), say("x")])
    handlers = Handlers.of(*board_handlers(runtime.paths, config, runtime, model))
    _enqueue(runtime)
    runner = BoardRunner(runtime.paths.state_db, handlers, lease=timedelta(minutes=5),
                         hook=proposal_notifier(config), spawn=_inline)  # fmt: skip

    _drain(runner)

    assert _outbox(runtime) == []


def test_unexpected_exception_records_only_the_type(runtime: TradingRuntime) -> None:
    class Leaky:
        kind = "market_scan"
        uses_llm = False
        toolsets = ("market",)

        def run(self, claim: Claim) -> Mapping[str, object]:
            raise RuntimeError("sk-live-SECRET123 in a message")

    board = Board.open(runtime.paths.state_db)
    board.create_run("p", [TaskSpec("s", "market_scan")], trigger="cli:x")
    claim = board.claim("w", ("market_scan",), lease=timedelta(minutes=1))
    assert claim is not None

    assert execute(board, Leaky(), claim) == "ready"
    (task,) = run_tasks(board.connection, claim.run_id)
    assert task.error == "unexpected RuntimeError (see logs)"
    board.close()


def test_retryable_failure_then_success(runtime: TradingRuntime) -> None:
    class Flaky:
        kind = "market_scan"
        uses_llm = False
        toolsets = ("market",)
        calls = 0

        def run(self, claim: Claim) -> Mapping[str, object]:
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise TaskFailed("timeout")
            return {"top": []}

    board = Board.open(runtime.paths.state_db, backoff=timedelta(0))
    board.create_run("p", [TaskSpec("s", "market_scan")], trigger="cli:x")
    first = board.claim("w", ("market_scan",), lease=timedelta(minutes=1))
    assert first is not None
    assert execute(board, Flaky(), first) == "ready"
    second = board.claim("w", ("market_scan",), lease=timedelta(minutes=1))
    assert second is not None
    assert execute(board, Flaky(), second) == "done"
    board.close()


def test_runner_without_llm_key_serves_only_the_scan(runtime: TradingRuntime) -> None:
    runner = build_runner(runtime.paths, runtime.config, runtime, model=None)
    try:
        assert runner.kinds == frozenset({"market_scan"})
    finally:
        runner.close()


def test_board_delegator_uses_configured_iteration_pool(runtime: TradingRuntime) -> None:
    from taos.config.loader import load_config  # noqa: PLC0415

    runtime.paths.config.write_text(
        CONFIG + "pipeline:\n  delegate_iteration_pool: 16\n", encoding="utf-8"
    )
    config = load_config(runtime.paths.config)
    handlers = board_handlers(runtime.paths, config, runtime, ScriptedModelClient([]))

    (analyst,) = [h for h in handlers if isinstance(h, AnalystBriefHandler)]
    assert isinstance(analyst.delegator, Delegator)
    assert analyst.delegator.remaining_iterations == 16
