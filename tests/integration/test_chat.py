import json
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos import chat
from taos.chat import ChatOptions, run_chat
from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, ToolCall, Usage
from taos.obs import logging as obs_logging
from taos.runtime import profile_lock
from tests.integration.test_operator import FakeSource

runner = CliRunner()
FAKE_KEY = "sk-ant-FAKE-chat-key-value-00000001"


@pytest.fixture(autouse=True)
def _release_logging() -> Iterator[None]:
    yield
    obs_logging.shutdown_logging()


def _profile() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.env.write_text(f"ANTHROPIC_API_KEY={FAKE_KEY}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    return paths


def _script(tmp_path: Path, responses: list[dict[str, object]]) -> Path:
    path = tmp_path / "script.json"
    path.write_text(json.dumps(responses), encoding="utf-8")
    return path


def _sessions(paths: ProfilePaths) -> list[tuple[str, str, str]]:
    conn = sqlite3.connect(paths.state_db)
    try:
        return conn.execute("SELECT id, status, system_prompt FROM sessions").fetchall()
    finally:
        conn.close()


ECHO_SCRIPT: list[dict[str, object]] = [
    {"tool_calls": [{"id": "c1", "name": "echo", "arguments": {"text": "halo dunia"}}]},
    {"content": "Echo mengembalikan: halo dunia", "usage": {"input_tokens": 7, "output_tokens": 3}},
]


def test_chat_answers_and_calls_echo(tmp_path: Path) -> None:
    paths = _profile()
    script = _script(tmp_path, ECHO_SCRIPT)

    result = runner.invoke(
        app,
        ["chat", "--profile", "demo", "--provider-script", str(script)],
        input="tolong panggil echo\n/exit\n",
    )

    assert result.exit_code == 0, result.output
    assert "Echo mengembalikan: halo dunia" in result.output
    assert "echo: ok" in result.output
    assert "7 in / 3 out" in result.output
    ((session_id, status, _prompt),) = _sessions(paths)
    assert status == "ended"
    assert session_id in result.output


def test_logs_are_tagged_and_free_of_secrets(tmp_path: Path) -> None:
    paths = _profile()
    script = _script(tmp_path, ECHO_SCRIPT)

    result = runner.invoke(
        app, ["chat", "-p", "demo", "--provider-script", str(script)], input="hai\n"
    )
    obs_logging.shutdown_logging()

    ((session_id, _status, _prompt),) = _sessions(paths)
    log = (paths.logs / "taos.log").read_text(encoding="utf-8")
    assert f"[{session_id}]" in log
    for name in ("taos.log", "errors.log", "trades.log"):
        assert FAKE_KEY not in (paths.logs / name).read_text(encoding="utf-8")
    assert FAKE_KEY not in result.output


def test_resume_uses_byte_identical_prompt(tmp_path: Path) -> None:
    paths = _profile()
    first = run_chat(
        ChatOptions(profile="demo"),
        model=ScriptedModelClient([NormalizedResponse("satu", (), "stop", Usage(), "m")]),
        read_line=_lines("pertama", "/exit"),
        write=lambda _text: None,
    )
    assert first == 0
    ((session_id, _status, stored_prompt),) = _sessions(paths)
    # Config berubah setelah sesi dibuat: prompt sesi lama tetap tidak boleh berubah.
    paths.config.write_text("equity_allocation: 999\n", encoding="utf-8")
    model = ScriptedModelClient([NormalizedResponse("dua", (), "stop", Usage(), "m")])
    lines: list[str] = []

    second = run_chat(
        ChatOptions(profile="demo", resume=session_id),
        model=model,
        read_line=_lines("kedua", "/exit"),
        write=lines.append,
    )

    assert second == 0
    assert model.calls[0]["system"] == stored_prompt
    sent = [m.content for m in model.calls[0]["messages"]]  # type: ignore[attr-defined]
    assert sent == ["pertama", "satu", "kedua"]
    assert any("dua" in line for line in lines)


def test_missing_api_key_fails_clearly() -> None:
    init_profile("demo")

    result = runner.invoke(app, ["chat", "--profile", "demo"], input="/exit\n")

    assert result.exit_code == 1
    assert "ANTHROPIC_API_KEY" in result.output


def test_missing_profile_fails_clearly() -> None:
    result = runner.invoke(app, ["chat", "--profile", "ghost"])

    assert result.exit_code == 1
    assert "taos init ghost" in result.output


def test_invalid_config_fails_clearly() -> None:
    paths = _profile()
    paths.config.write_text("risk:\n  max_leverage: 0.5\n", encoding="utf-8")

    result = runner.invoke(app, ["chat", "--profile", "demo"])

    assert result.exit_code == 1
    assert "risk.max_leverage" in result.output


def test_unknown_session_fails_clearly() -> None:
    _profile()

    result = runner.invoke(app, ["chat", "-p", "demo", "--resume", "nope"])

    assert result.exit_code == 1
    assert "nope" in result.output


def test_unknown_toolset_fails_clearly(tmp_path: Path) -> None:
    _profile()
    script = _script(tmp_path, [])

    result = runner.invoke(
        app, ["chat", "-p", "demo", "--toolsets", "nonexistent", "--provider-script", str(script)]
    )

    assert result.exit_code == 1
    assert "nonexistent" in result.output


def test_model_error_is_reported_and_chat_continues(tmp_path: Path) -> None:
    _profile()
    script = _script(tmp_path, [])  # habis: setiap panggilan gagal

    result = runner.invoke(
        app, ["chat", "-p", "demo", "--provider-script", str(script)], input="a\nb\n/exit\n"
    )

    assert result.exit_code == 0
    assert result.output.count("exhausted") == 2


def test_eof_ends_session() -> None:
    paths = _profile()

    code = run_chat(
        ChatOptions(profile="demo"),
        model=ScriptedModelClient([]),
        read_line=_raise_eof,
        write=lambda _text: None,
    )

    assert code == 0
    assert _sessions(paths)[0][1] == "ended"


def _lines(*items: str) -> Callable[[str], str]:
    remaining = iter(items)
    return lambda _prompt: next(remaining)


def _raise_eof(_prompt: str = "") -> str:
    raise EOFError


def test_interrupt_flag_is_cleared_between_turns() -> None:
    _profile()
    responses = [NormalizedResponse(t, (), "stop", Usage(), "m") for t in ("a", "b")]
    lines: list[str] = []

    run_chat(
        ChatOptions(profile="demo"),
        model=ScriptedModelClient(responses),
        read_line=_lines("one", "two", "/exit"),
        write=lines.append,
        on_agent=lambda agent: agent.interrupt.set("stale"),
    )

    joined = "\n".join(lines)
    assert "a" in joined
    assert "b" in joined
    assert "interrupted" not in joined


# --- toolset trading di chat (F2-7) --------------------------------------------------------


def _trading_profile() -> ProfilePaths:
    paths = _profile()
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    return paths


def test_chat_with_trading_toolsets_opens_paper_position() -> None:

    paths = _trading_profile()
    order = {"symbol": "BTC/USDT", "side": "buy", "type": "market", "qty": "0.05",
             "stop_loss": "97", "rationale": "chat test"}  # fmt: skip
    model = ScriptedModelClient([
        NormalizedResponse("", (ToolCall("c1", "propose_order", order),), "tool_calls",
                           Usage(1, 1), "m"),
        NormalizedResponse("Bought.", (), "stop", Usage(1, 1), "m"),
    ])  # fmt: skip
    lines = iter(["buy a little BTC", "/exit"])
    output: list[str] = []

    code = run_chat(
        ChatOptions("demo", toolsets=("market", "account", "trade", "journal")),
        model=model,
        read_line=lambda _prompt: next(lines),
        write=output.append,
        market_source=FakeSource(),  # type: ignore[arg-type]
    )

    assert code == 0, output
    assert "  ⚙ propose_order: ok" in output
    conn = sqlite3.connect(paths.trades_db)
    try:
        qty, stop = conn.execute("SELECT qty, stop_price FROM positions").fetchone()
    finally:
        conn.close()
    assert (qty, stop) == ("0.04995", "97")
    with profile_lock(paths):  # lock profil dilepas saat chat selesai
        pass


def test_chat_trading_refuses_when_profile_is_busy() -> None:

    paths = _trading_profile()
    output: list[str] = []

    with profile_lock(paths):
        code = run_chat(
            ChatOptions("demo", toolsets=("market",)),
            model=object(),  # type: ignore[arg-type]
            read_line=lambda _prompt: "/exit",
            write=output.append,
        )

    assert code == 1
    assert any("in use by another process" in line for line in output)
    assert _sessions(paths) == []  # penolakan tidak meninggalkan sesi yatim


def test_trading_runtime_refused_outside_paper_mode() -> None:
    _trading_profile()
    setup = chat._load_profile("demo")  # pyright: ignore[reportPrivateUsage]
    live = replace(setup, config=setup.config.model_copy(update={"mode": "live"}))

    with pytest.raises(chat.ChatError, match="paper only"):  # noqa: SIM117
        with chat._trading_runtime(live, ("trade",), FakeSource()):  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
            pass


# --- delegate di chat CLI (FR-SUB-01) ------------------------------------------------------

BRIEF = (
    '{"domain": "technical_scanner", "bias": "bearish", "score": -0.3, "confidence": 0.6,'
    ' "one_line_summary": "BTC under its 50 EMA", "red_flags": []}'
)


def _delegating_chat(*extra: NormalizedResponse) -> tuple[int, list[str]]:
    model = ScriptedModelClient([
        NormalizedResponse("", (ToolCall("c1", "delegate", {
            "role": "technical_scanner", "symbol": "BTC/USDT", "question": "trend?"}),),
            "tool_calls", Usage(1, 1), "m"),
        *extra,
    ])  # fmt: skip
    lines = iter(["what does the analyst think of BTC?", "/exit"])
    output: list[str] = []
    code = run_chat(
        ChatOptions("demo", toolsets=("market", "delegate")),
        model=model,
        read_line=lambda _prompt: next(lines),
        write=output.append,
        market_source=FakeSource(),  # type: ignore[arg-type]
    )
    return code, output


def test_chat_can_delegate_and_child_cost_goes_to_the_parent() -> None:
    paths = _trading_profile()

    code, output = _delegating_chat(
        NormalizedResponse(BRIEF, (), "stop", Usage(1, 1), "m"),  # child
        NormalizedResponse("Analyst is bearish.", (), "stop", Usage(1, 1), "m"),
    )

    assert code == 0, output
    assert "  ⚙ delegate: ok" in output
    assert "Analyst is bearish." in output
    conn = sqlite3.connect(paths.trades_db)
    try:
        rows = conn.execute("SELECT DISTINCT session_id, task FROM llm_costs").fetchall()
    finally:
        conn.close()
    assert {task for _s, task in rows} == {"agent", "delegate"}
    assert len({s for s, _t in rows}) == 1  # biaya child dicatat di sesi parent


def test_chat_child_cannot_trade() -> None:
    paths = _trading_profile()
    order = {"symbol": "BTC/USDT", "side": "buy", "type": "market", "qty": "0.05"}

    code, output = _delegating_chat(
        NormalizedResponse("", (ToolCall("x", "propose_order", order),), "tool_calls",
                           Usage(1, 1), "m"),  # child mencoba trade
        NormalizedResponse(BRIEF, (), "stop", Usage(1, 1), "m"),
        NormalizedResponse("ok", (), "stop", Usage(1, 1), "m"),
    )  # fmt: skip

    assert code == 0, output
    conn = sqlite3.connect(paths.trades_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0] == 0
    finally:
        conn.close()


def test_chat_delegate_needs_a_paper_trading_runtime() -> None:
    _trading_profile()
    setup = chat._load_profile("demo")  # pyright: ignore[reportPrivateUsage]
    live = replace(setup, config=setup.config.model_copy(update={"mode": "live"}))

    with pytest.raises(chat.ChatError, match="paper only"):  # noqa: SIM117
        with chat._trading_runtime(live, ("delegate",), FakeSource()):  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
            pass
