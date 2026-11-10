"""F5-5 (#92): sub-agent delegate + AnalystBrief (FR-SUB-01..04)."""

import threading
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest

from taos.agents.brief import AnalystBrief, BriefError, parse_brief
from taos.agents.delegate import DelegationError, DelegationLimits, Delegator
from taos.config.profile import init_profile
from taos.core.session_store import SessionStore
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import LlmResult, NormalizedResponse, ToolCall, Usage
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.tools.builtin.delegate_tools import register_delegate_tools
from taos.tools.builtin.market import register_market_tools
from taos.tools.builtin.trade import register_trade_tools
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry
from tests.integration.test_operator import FakeSource

D = Decimal
BRIEF = (
    '{"domain": "technical_scanner", "bias": "bullish", "score": 0.4, "confidence": 0.7,'
    ' "one_line_summary": "BTC above 20/50 EMA, momentum rising", "red_flags": ["low volume"]}'
)


def say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


def call(name: str, **args: object) -> NormalizedResponse:
    return NormalizedResponse("", (ToolCall("c1", name, args),), "tool_calls", Usage(1, 1), "m")


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


def _delegator(
    rt: TradingRuntime, *responses: NormalizedResponse, limits: DelegationLimits | None = None
) -> Delegator:
    ctx = TradingContext(oms=rt.oms, market=rt.market, venue="paper", symbols=("BTC/USDT",))
    return Delegator(
        state_db=rt.paths.state_db, profile="demo", model_name="m",
        model=ScriptedModelClient(responses),
        registrars={
            "market": lambda r: register_market_tools(r, ctx),
            # Salah konfigurasi yang disengaja: trade tersedia, tetapi tidak ada role yang boleh.
            "trade": lambda r: register_trade_tools(r, ctx),
        },
        limits=limits,
    )  # fmt: skip


# --- AnalystBrief ---------------------------------------------------------------------------


def test_brief_is_parsed_with_decimals() -> None:
    brief = parse_brief(f"Here you go:\n{BRIEF}", "technical_scanner")

    assert brief.score == D("0.4")
    assert isinstance(brief.confidence, Decimal)
    assert brief.red_flags == ("low volume",)


@pytest.mark.parametrize(
    "text",
    [
        "no json at all",
        BRIEF.replace("0.4", "1.5"),  # skor di luar -1..1
        BRIEF.replace('"bullish"', '"moon"'),
        BRIEF.replace("BTC above", "x" * 200),  # ringkasan > 160
        BRIEF.replace('"red_flags"', '"extra": 1, "red_flags"'),  # field asing
    ],
)
def test_invalid_briefs_are_failures(text: str) -> None:
    with pytest.raises(BriefError):
        parse_brief(text, "technical_scanner")


def test_brief_domain_must_match_the_role() -> None:
    with pytest.raises(BriefError, match="expected sentiment"):
        parse_brief(BRIEF, "sentiment")


# --- delegasi -------------------------------------------------------------------------------


def test_child_returns_a_validated_brief(runtime: TradingRuntime) -> None:
    delegator = _delegator(runtime, call("get_quote", symbol="BTC/USDT"), say(BRIEF))

    result = delegator.delegate("technical_scanner", "Is BTC trending up?", "we hold 0.1 BTC")

    brief = AnalystBrief.model_validate(result["brief"])
    assert brief.bias == "bullish"


def test_child_cannot_call_trade(runtime: TradingRuntime) -> None:
    """Kriteria F5: child tidak bisa memanggil `trade`, walau toolset itu terdaftar."""
    order = call("propose_order", symbol="BTC/USDT", side="buy", type="market", qty="0.1")
    delegator = _delegator(runtime, order, say(BRIEF))

    delegator.delegate("technical_scanner", "Buy BTC now")

    store = SessionStore.open(runtime.paths.state_db)
    try:
        intents = runtime.oms.journal.connection.execute(
            "SELECT COUNT(*) FROM order_intents"
        ).fetchone()[0]
    finally:
        store.close()
    assert intents == 0


def test_research_roles_do_not_receive_parent_context() -> None:
    from taos.agents.delegate import _task  # pyright: ignore[reportPrivateUsage]  # noqa: PLC0415
    from taos.agents.roles import ROLES  # noqa: PLC0415

    research = _task(ROLES["sentiment"], "Mood on SOL?", "balance 1234.56 USDT")
    technical = _task(ROLES["technical_scanner"], "Trend?", "we hold 0.1 BTC")

    assert "1234.56" not in research
    assert "Mood on SOL?" in research
    assert "we hold 0.1 BTC" in technical


def test_missing_research_service_is_a_child_failure(runtime: TradingRuntime) -> None:
    delegator = Delegator(state_db=runtime.paths.state_db, profile="demo", model_name="m",
                          model=ScriptedModelClient(()), registrars={})  # fmt: skip

    with pytest.raises(DelegationError, match="not available"):
        delegator.delegate("sentiment", "Mood on SOL?")


def test_invalid_child_output_is_a_child_failure(runtime: TradingRuntime) -> None:
    delegator = _delegator(runtime, say("I think it goes up."))

    with pytest.raises(DelegationError, match="technical_scanner analyst failed"):
        delegator.delegate("technical_scanner", "Is BTC trending up?")


def test_unknown_role_is_refused(runtime: TradingRuntime) -> None:
    with pytest.raises(DelegationError, match="unknown role"):
        _delegator(runtime).delegate("whale_onchain", "whales?")  # ditunda ke F7 (B31)


def test_iteration_budget_is_shared_and_exhausts(runtime: TradingRuntime) -> None:
    limits = DelegationLimits(iteration_pool=2, child_iterations=2)
    delegator = _delegator(runtime, say(BRIEF), say(BRIEF), limits=limits)

    delegator.delegate("technical_scanner", "first")
    assert delegator.remaining_iterations == 1  # jatah 2, terpakai 1, sisanya kembali ke kolam
    delegator.delegate("technical_scanner", "second")
    with pytest.raises(DelegationError, match="budget"):
        delegator.delegate("technical_scanner", "third")


def test_concurrent_children_are_capped(runtime: TradingRuntime) -> None:
    release, started = threading.Event(), threading.Event()

    class Slow(ScriptedModelClient):
        def complete(self, **kwargs: Any) -> LlmResult:  # type: ignore[override]
            started.set()
            release.wait(5)
            return super().complete(**kwargs)

    ctx = TradingContext(oms=runtime.oms, market=runtime.market, venue="paper",
                         symbols=("BTC/USDT",))  # fmt: skip
    delegator = Delegator(state_db=runtime.paths.state_db, profile="demo", model_name="m",
                          model=Slow((say(BRIEF),)),
                          registrars={"market": lambda r: register_market_tools(r, ctx)},
                          limits=DelegationLimits(max_children=1))  # fmt: skip
    first = threading.Thread(target=lambda: delegator.delegate("technical_scanner", "slow one"))
    first.start()
    assert started.wait(5)
    try:
        with pytest.raises(DelegationError, match="at most 1"):
            delegator.delegate("technical_scanner", "second")
    finally:
        release.set()
        first.join(5)


def test_delegate_tool_errors_reach_the_parent_as_results(runtime: TradingRuntime) -> None:
    registry = ToolRegistry()
    register_delegate_tools(registry, _delegator(runtime, say("not json")))
    view = registry.view(("delegate",))

    result = Dispatcher(view).dispatch(
        ToolCall("c1", "delegate", {"role": "technical_scanner", "goal": "trend?"})
    )

    assert result.status == "failed"
    assert "analyst failed" in result.content


def test_telegram_agent_can_delegate_and_child_cost_goes_to_the_parent(
    runtime: TradingRuntime,
) -> None:
    from taos.gateway.agent_chat import build_agent_factory  # noqa: PLC0415

    parent_calls = [
        call("delegate", role="technical_scanner", goal="BTC trend?"),
        say(BRIEF),  # jawaban child (model yang sama dipakai bersama)
        say("Analyst says bullish with low volume."),
    ]
    factory = build_agent_factory(runtime, runtime.config, ScriptedModelClient(parent_calls))
    store = SessionStore.open(runtime.paths.state_db)
    try:
        agent = factory(store)
        result = agent.run_turn("what do analysts think about BTC?")
    finally:
        store.close()

    assert result.text == "Analyst says bullish with low volume."
    assert any(r.name == "delegate" and r.status == "succeeded" for r in result.tool_results)
    sessions = runtime.oms.journal.connection.execute(
        "SELECT DISTINCT session_id, task FROM llm_costs ORDER BY task"
    ).fetchall()
    assert {task for _s, task in sessions} == {"agent", "delegate"}
    assert len({s for s, _t in sessions}) == 1  # biaya child dicatat di sesi parent
