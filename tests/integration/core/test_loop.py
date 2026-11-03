import json
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from taos.core.budget import IterationBudget
from taos.core.interrupt import InterruptFlag
from taos.core.loop import Agent, AgentSettings
from taos.core.session_store import SessionStore
from taos.core.stop_gate import MAX_NUDGES, Nudge, TurnView
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import (
    LlmResult,
    Message,
    NormalizedResponse,
    PermanentLlmError,
    ToolCall,
    ToolSpec,
    Usage,
)
from taos.prompt.builder import PromptDriftError, SystemPrompt
from taos.tools.builtin.debug import register_debug_tools
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolEntry, ToolRegistry

PROMPT = SystemPrompt.of("You are TAOS (test).\n")


def text(content: str, tokens: int = 1) -> NormalizedResponse:
    return NormalizedResponse(content, (), "stop", Usage(tokens, tokens), "m")


def calls(*items: tuple[str, str, dict[str, Any]]) -> NormalizedResponse:
    tool_calls = tuple(ToolCall(i, n, a) for i, n, a in items)
    return NormalizedResponse("", tool_calls, "tool_calls", Usage(1, 1), "m")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SessionStore]:
    opened = SessionStore.open(tmp_path / "state.db")
    yield opened
    opened.close()


def _registry(extra: Sequence[ToolEntry] = ()) -> ToolRegistry:
    registry = ToolRegistry()
    register_debug_tools(registry)
    for entry in extra:
        registry.register(entry)
    return registry


def _agent(  # noqa: PLR0913 - helper test
    store: SessionStore,
    model: Any,
    *,
    registry: ToolRegistry | None = None,
    max_iterations: int = 10,
    checkers: Sequence[Any] = (),
    interrupt: InterruptFlag | None = None,
    prompt: SystemPrompt = PROMPT,
) -> Agent:
    session = store.create_session(
        profile="demo", model="m", system_prompt=PROMPT.text, toolsets=("debug",)
    )
    view = (registry or _registry()).view(["debug"])
    return Agent(
        session=session,
        prompt=prompt,
        store=store,
        model=model,
        dispatcher=Dispatcher(view),
        tools=view.specs(),
        settings=AgentSettings(max_iterations=max_iterations, max_output_tokens=500),
        stop_checkers=checkers,
        interrupt=interrupt or InterruptFlag(),
    )


# --- jalur normal --------------------------------------------------------------------------


def test_plain_answer(store: SessionStore) -> None:
    model = ScriptedModelClient([text("Halo!")])
    agent = _agent(store, model)

    result = agent.run_turn("hai")

    assert result.status == "completed"
    assert result.text == "Halo!"
    assert result.iterations == 1
    assert store.load_messages(agent.session_id) == (
        Message(role="user", content="hai"),
        Message(role="assistant", content="Halo!"),
    )
    call = model.calls[0]
    assert call["system"] == PROMPT.text
    assert [t.name for t in call["tools"]] == ["echo", "utc_now"]  # type: ignore[attr-defined]


def test_tool_call_then_answer(store: SessionStore) -> None:
    model = ScriptedModelClient(
        [calls(("c1", "echo", {"text": "ping"})), text("Tool bilang ping.")]
    )
    agent = _agent(store, model)

    result = agent.run_turn("panggil echo")

    assert result.status == "completed"
    assert result.text == "Tool bilang ping."
    assert result.iterations == 2
    assert [r.name for r in result.tool_results] == ["echo"]
    history = store.load_messages(agent.session_id)
    assert [m.role for m in history] == ["user", "assistant", "tool", "assistant"]
    assert json.loads(history[2].content)["data"] == {"text": "ping"}
    assert store.tool_call_status(agent.session_id, "c1") == "succeeded"
    # Panggilan kedua ke model membawa hasil tool.
    second_messages = model.calls[1]["messages"]
    assert second_messages[-1].role == "tool"  # type: ignore[index]


def test_usage_and_cost_are_recorded(store: SessionStore) -> None:
    model = ScriptedModelClient([calls(("c1", "utc_now", {})), text("ok", tokens=5)])
    agent = _agent(store, model)

    result = agent.run_turn("jam berapa")

    assert result.usage == Usage(6, 6)
    record = store.get_session(agent.session_id)
    assert (record.input_tokens, record.output_tokens) == (6, 6)
    rows = store.connection.execute("SELECT COUNT(*) FROM model_usage").fetchone()
    assert rows[0] == 2


def test_history_carries_over_between_turns(store: SessionStore) -> None:
    model = ScriptedModelClient([text("satu"), text("dua")])
    agent = _agent(store, model)

    agent.run_turn("pertama")
    agent.run_turn("kedua")

    second = model.calls[1]["messages"]
    assert [m.content for m in second] == ["pertama", "satu", "kedua"]  # type: ignore[attr-defined]


# --- tool call bermasalah ------------------------------------------------------------------


def test_unknown_tool_becomes_error_result(store: SessionStore) -> None:
    model = ScriptedModelClient([calls(("c1", "launch_rocket", {})), text("maaf")])
    agent = _agent(store, model)

    result = agent.run_turn("x")

    assert result.status == "completed"
    assert result.tool_results[0].status == "failed"
    assert "unknown tool" in result.tool_results[0].content
    assert store.tool_call_status(agent.session_id, "c1") == "failed"


def test_duplicate_calls_in_one_response_are_dropped(store: SessionStore) -> None:
    executed: list[str] = []
    spy = ToolEntry(
        "spy",
        "debug",
        "spy",
        {"type": "object", "properties": {"x": {"type": "integer"}}},
        lambda x=0: executed.append(str(x)) or "ok",
    )
    model = ScriptedModelClient(
        [
            calls(("c1", "spy", {"x": 1}), ("c2", "spy", {"x": 1}), ("c3", "spy", {"x": 2})),
            text("done"),
        ]
    )
    agent = _agent(store, model, registry=_registry([spy]))

    result = agent.run_turn("x")

    assert executed == ["1", "2"]
    assert [r.call_id for r in result.tool_results] == ["c1", "c3"]
    assistant = store.load_messages(agent.session_id)[1]
    assert [c.id for c in assistant.tool_calls] == ["c1", "c3"]


# --- anggaran dan grace --------------------------------------------------------------------


def test_budget_exhaustion_triggers_one_grace_call(store: SessionStore) -> None:
    looping = [calls((f"c{i}", "utc_now", {})) for i in range(3)]
    model = ScriptedModelClient([*looping, text("Ringkasan: anggaran habis.")])
    agent = _agent(store, model, max_iterations=3)

    result = agent.run_turn("loop terus")

    assert result.status == "budget_exhausted"
    assert result.text == "Ringkasan: anggaran habis."
    assert result.iterations == 3
    grace = model.calls[-1]
    assert grace["tools"] == ()
    assert "budget" in grace["messages"][-1].content.lower()  # type: ignore[index]


def test_iteration_budget_is_thread_safe() -> None:
    budget = IterationBudget(1000)
    consumed: list[bool] = []

    def worker() -> None:
        consumed.extend(budget.try_consume() for _ in range(300))

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert consumed.count(True) == 1000
    assert budget.remaining == 0


# --- interrupt -----------------------------------------------------------------------------


class SlowModel:
    """Model yang macet sampai `release` di-set, untuk menguji interrupt saat menunggu."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.started = threading.Event()

    def complete(self, **_kwargs: object) -> LlmResult:
        self.started.set()
        self.release.wait(10)
        raise PermanentLlmError("released")


def test_interrupt_while_waiting_for_model(store: SessionStore) -> None:
    model = SlowModel()
    flag = InterruptFlag()
    agent = _agent(store, model, interrupt=flag)

    def trigger() -> None:
        model.started.wait(5)
        flag.set("operator /kill")

    threading.Thread(target=trigger).start()
    started = time.monotonic()
    result = agent.run_turn("x")
    model.release.set()

    assert result.status == "interrupted"
    assert time.monotonic() - started < 1.0
    assert "operator /kill" in (result.error or "")


def test_interrupt_before_turn_stops_immediately(store: SessionStore) -> None:
    flag = InterruptFlag()
    flag.set("stop")
    model = ScriptedModelClient([text("never")])
    agent = _agent(store, model, interrupt=flag)

    result = agent.run_turn("x")

    assert result.status == "interrupted"
    assert model.calls == []


def test_interrupt_between_tools_closes_remaining_calls(store: SessionStore) -> None:
    flag = InterruptFlag()
    first = ToolEntry("first", "debug", "f", {"type": "object"}, lambda: flag.set("kill") or "ok")
    second = ToolEntry("second", "debug", "s", {"type": "object"}, lambda: "should not run")
    model = ScriptedModelClient([calls(("c1", "first", {}), ("c2", "second", {}))])
    agent = _agent(store, model, registry=_registry([first, second]), interrupt=flag)

    result = agent.run_turn("x")

    assert result.status == "interrupted"
    assert store.tool_call_status(agent.session_id, "c1") == "succeeded"
    assert store.tool_call_status(agent.session_id, "c2") == "interrupted"
    assert [r.call_id for r in result.tool_results] == ["c1"]


# --- gerbang berhenti ----------------------------------------------------------------------


def test_stop_gate_nudges_then_accepts(store: SessionStore) -> None:
    seen: list[str] = []

    def checker(view: TurnView) -> Nudge | None:
        seen.append(view.final_text)
        return Nudge("Verify first.") if len(seen) == 1 else None

    model = ScriptedModelClient([text("draft"), text("verified")])
    agent = _agent(store, model, checkers=[checker])

    result = agent.run_turn("x")

    assert result.status == "completed"
    assert result.text == "verified"
    assert result.nudges == 1
    nudge = model.calls[1]["messages"][-1]  # type: ignore[index]
    assert nudge.role == "user"
    assert "Verify first." in nudge.content


def test_stop_gate_gives_up_after_max_nudges(store: SessionStore) -> None:
    model = ScriptedModelClient([text(f"try {i}") for i in range(MAX_NUDGES + 1)])
    agent = _agent(store, model, checkers=[lambda _view: Nudge("again")])

    result = agent.run_turn("x")

    assert result.status == "completed"
    assert result.nudges == MAX_NUDGES
    assert len(model.calls) == MAX_NUDGES + 1


def test_failing_checker_is_treated_as_nudge(store: SessionStore) -> None:
    def broken(_view: TurnView) -> Nudge | None:
        raise RuntimeError("checker bug")

    model = ScriptedModelClient([text("a"), text("b"), text("c"), text("d")])
    agent = _agent(store, model, checkers=[broken])

    assert agent.run_turn("x").nudges == MAX_NUDGES


# --- error dan prompt ----------------------------------------------------------------------


def test_model_error_ends_turn_without_crash(store: SessionStore) -> None:
    agent = _agent(store, ScriptedModelClient([]))

    result = agent.run_turn("x")

    assert result.status == "error"
    assert "exhausted" in (result.error or "")


def test_prompt_drift_is_refused(store: SessionStore) -> None:
    agent = _agent(store, ScriptedModelClient([text("x")]), prompt=SystemPrompt.of("other"))

    with pytest.raises(PromptDriftError):
        agent.run_turn("x")


def test_same_prompt_object_on_every_call(store: SessionStore) -> None:
    model = ScriptedModelClient([calls(("c1", "utc_now", {})), text("a"), text("b")])
    agent = _agent(store, model)

    agent.run_turn("one")
    agent.run_turn("two")

    assert {id(call["system"]) for call in model.calls} == {id(PROMPT.text)}


def test_tool_specs_are_frozen_for_session(store: SessionStore) -> None:
    registry = _registry()
    model = ScriptedModelClient([text("a"), text("b")])
    agent = _agent(store, model, registry=registry)

    agent.run_turn("one")
    registry.register(ToolEntry("late", "debug", "l", {"type": "object"}, lambda: 1))
    agent.run_turn("two")

    assert model.calls[0]["tools"] == model.calls[1]["tools"]


def test_tool_spec_type() -> None:
    assert isinstance(_registry().view(["debug"]).specs()[0], ToolSpec)
