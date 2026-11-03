import json
from pathlib import Path

import pytest

from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import Message, PermanentLlmError, ToolCall, Usage

USER = (Message(role="user", content="hi"),)


def test_from_file_and_order(tmp_path: Path) -> None:
    path = tmp_path / "script.json"
    path.write_text(
        json.dumps(
            [
                {"tool_calls": [{"id": "c1", "name": "echo", "arguments": {"text": "x"}}]},
                {"content": "done", "usage": {"input_tokens": 3, "output_tokens": 2}},
            ]
        )
    )
    client = ScriptedModelClient.from_file(path)

    first = client.complete(system="S", messages=USER).response
    second = client.complete(system="S", messages=USER).response

    assert first.finish_reason == "tool_calls"
    assert first.tool_calls == (ToolCall("c1", "echo", {"text": "x"}),)
    assert second.content == "done"
    assert second.finish_reason == "stop"
    assert second.usage == Usage(3, 2)
    assert len(client.calls) == 2

    with pytest.raises(PermanentLlmError, match="exhausted"):
        client.complete(system="S", messages=USER)


def test_script_must_be_a_list(tmp_path: Path) -> None:
    path = tmp_path / "script.json"
    path.write_text("{}")

    with pytest.raises(ValueError, match="list"):
        ScriptedModelClient.from_file(path)
