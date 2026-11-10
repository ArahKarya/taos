"""F5-1 (#88): toolset `memory`, kait konteks agent, dan `/memory` operator."""

from datetime import date
from decimal import Decimal

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import RiskConfig
from taos.core.loop import Agent
from taos.core.session_store import SessionStore
from taos.gateway.memory_command import memory_command
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, ToolCall, Usage
from taos.memory.store import AGENT_NOTES, OPERATOR_PROFILE, MemoryStore
from taos.prompt.builder import PromptInputs, build_system_prompt
from taos.tools.builtin.memory_tools import register_memory_tools
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry

D = Decimal


@pytest.fixture
def paths() -> ProfilePaths:
    return init_profile("demo").paths


def _agent(paths: ProfilePaths, *responses: NormalizedResponse, **kw: object) -> Agent:
    registry = ToolRegistry()
    register_memory_tools(registry, paths.state_db, **kw)  # type: ignore[arg-type]
    view = registry.view(("memory",))
    inputs = PromptInputs("demo", "paper", "USDT", D(300), RiskConfig(), ("memory",),
                          date(2026, 11, 10))  # fmt: skip
    prompt = build_system_prompt(inputs)
    store = SessionStore.open(paths.state_db)
    record = store.create_session(profile="demo", model="m", system_prompt=prompt.text,
                                  toolsets=("memory",))  # fmt: skip
    return Agent(session=record, prompt=prompt, store=store,
                 model=ScriptedModelClient(responses), dispatcher=Dispatcher(view),
                 tools=view.specs())  # fmt: skip


def _call(name: str, **args: object) -> NormalizedResponse:
    return NormalizedResponse("", (ToolCall("c1", name, args),), "tool_calls", Usage(1, 1), "m")


def _say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


def _notes(paths: ProfilePaths, kind: str = AGENT_NOTES) -> list[str]:
    store = MemoryStore.open(paths.state_db)
    try:
        return store.entries(kind)  # type: ignore[arg-type]
    finally:
        store.close()


def test_agent_saves_a_lesson(paths: ProfilePaths) -> None:
    agent = _agent(paths, _call("memory_add", text="SOL pumps fade within 2h"), _say("noted"))

    agent.run_turn("remember that SOL pumps fade fast")

    assert _notes(paths) == ["SOL pumps fade within 2h"]


def test_agent_marks_outside_text_as_external(paths: ProfilePaths) -> None:
    agent = _agent(paths, _call("memory_add", text="ETF flows positive", external=True), _say("ok"))

    agent.run_turn("save that")

    assert _notes(paths) == ["[external, unverified] ETF flows positive"]


def test_agent_can_only_propose_profile_changes(paths: ProfilePaths) -> None:
    agent = _agent(paths, _call("memory_propose_profile", text="prefers swing trades"),
                   _say("proposed"))  # fmt: skip

    agent.run_turn("I like swing trades")

    assert _notes(paths, OPERATOR_PROFILE) == []
    shown = memory_command(paths.state_db, [])
    assert "#1 prefers swing trades" in shown
    preview = memory_command(paths.state_db, ["accept", "1"])
    assert "exactly:\nprefers swing trades" in preview
    assert _notes(paths, OPERATOR_PROFILE) == []  # belum diterima tanpa kode cek isi
    code = preview.rsplit(" ", 1)[1]
    assert "Refused" in memory_command(paths.state_db, ["accept", "1", "000000"])
    assert "accepted" in memory_command(paths.state_db, ["accept", "1", code])
    assert _notes(paths, OPERATOR_PROFILE) == ["prefers swing trades"]


def test_refused_write_reaches_the_agent_as_a_tool_error(paths: ProfilePaths) -> None:
    secret = "sk-abcdefghijklmnopqrstuvwxyz0123456789ABCD"
    agent = _agent(paths, _call("memory_add", text=f"key {secret}"), _say("could not save"))

    result = agent.run_turn("save my key")

    assert result.text == "could not save"
    assert _notes(paths) == []


def test_memory_command_usage_and_forget(paths: ProfilePaths) -> None:
    store = MemoryStore.open(paths.state_db)
    proposal = store.propose_profile("no trading on Fridays")
    store.accept(proposal)
    store.close()

    assert memory_command(paths.state_db, ["nonsense"]).startswith("Usage")
    assert "Refused" in memory_command(paths.state_db, ["accept", "99"])
    assert "Removed" in memory_command(paths.state_db, ["forget", "Fridays"])
    assert _notes(paths, OPERATOR_PROFILE) == []


def test_context_hook_adds_fenced_memory_and_survives_failures(paths: ProfilePaths) -> None:
    def broken(_text: str) -> str:
        raise RuntimeError("journal locked")

    store = SessionStore.open(paths.state_db)
    ok = _agent(paths, _say("hi"))
    ok._context = lambda t: t + "\n<memory-context>x</memory-context>"  # pyright: ignore[reportPrivateUsage]
    ok.run_turn("hello")
    failing = _agent(paths, _say("still here"))
    failing._context = broken  # pyright: ignore[reportPrivateUsage]

    assert failing.run_turn("hello").text == "still here"
    stored = store.load_messages(ok.session_id)
    assert "<memory-context>" in str(stored[0].content)
    store.close()


def test_cli_memory_shows_and_decides(paths: ProfilePaths) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from taos.cli import app  # noqa: PLC0415

    store = MemoryStore.open(paths.state_db)
    store.propose_profile("risk-averse")
    store.close()
    runner = CliRunner()

    shown = runner.invoke(app, ["memory", "--profile", "demo"])
    preview = runner.invoke(app, ["memory", "--profile", "demo", "accept", "1"])
    code = preview.output.strip().rsplit(" ", 1)[1]
    decided = runner.invoke(app, ["memory", "--profile", "demo", "accept", "1", code])

    assert shown.exit_code == 0
    assert "#1 risk-averse" in shown.output
    assert "accepted" in decided.output


def test_show_lists_pending_first_even_when_memory_is_full(paths: ProfilePaths) -> None:
    store = MemoryStore.open(paths.state_db)
    for i in range(7):
        store.add(AGENT_NOTES, f"lesson {i} " + "price action matters " * 13)
    store.propose_profile("prefers spot only")
    store.close()

    shown = memory_command(paths.state_db, [])

    assert shown.startswith("Pending profile proposals")
    assert "#1 prefers spot only" in shown
    assert len(shown) <= 3500
