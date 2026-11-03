import dataclasses

import pytest

from taos.llm.providers import BUILTIN_PROVIDERS, get_provider
from taos.llm.types import Message, ToolCall, ToolSpec, Usage


def test_tool_call_arguments_are_read_only() -> None:
    source = {"text": "hi"}
    call = ToolCall(id="c1", name="echo", arguments=source)
    source["text"] = "changed"

    assert call.arguments["text"] == "hi"
    with pytest.raises(TypeError):
        call.arguments["text"] = "x"  # type: ignore[index]


def test_messages_are_frozen() -> None:
    message = Message(role="user", content="hi")

    with pytest.raises(dataclasses.FrozenInstanceError):
        message.content = "x"  # type: ignore[misc]


def test_tool_message_requires_tool_call_id() -> None:
    with pytest.raises(ValueError, match="tool_call_id"):
        Message(role="tool", content="result")


def test_only_assistant_messages_carry_tool_calls() -> None:
    call = ToolCall(id="c1", name="echo", arguments={})

    with pytest.raises(ValueError, match="assistant"):
        Message(role="user", content="", tool_calls=(call,))


def test_tool_spec_parameters_are_read_only() -> None:
    spec = ToolSpec(name="echo", description="d", parameters={"type": "object"})

    with pytest.raises(TypeError):
        spec.parameters["type"] = "array"  # type: ignore[index]


def test_usage_adds_up() -> None:
    total = Usage(1, 2, 3, 4) + Usage(10, 20, 30, 40)

    assert total == Usage(11, 22, 33, 44)


def test_usage_rejects_negative_tokens() -> None:
    with pytest.raises(ValueError, match="negative"):
        Usage(input_tokens=-1)


def test_builtin_anthropic_profile() -> None:
    profile = get_provider("anthropic")

    assert profile is BUILTIN_PROVIDERS["anthropic"]
    assert profile.wire == "anthropic_messages"
    assert profile.secret_name == "ANTHROPIC_API_KEY"
    assert profile.base_url.startswith("https://")
    assert profile.context_window("claude-sonnet-5-5") > 0


def test_unknown_provider_is_rejected() -> None:
    with pytest.raises(KeyError, match="nope"):
        get_provider("nope")
