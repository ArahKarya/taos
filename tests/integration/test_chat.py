import json
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.chat import ChatOptions, run_chat
from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, Usage
from taos.obs import logging as obs_logging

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
        app, ["chat", "-p", "demo", "--toolsets", "market", "--provider-script", str(script)]
    )

    assert result.exit_code == 1
    assert "market" in result.output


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
