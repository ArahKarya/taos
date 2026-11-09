import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from taos.llm.providers import get_provider
from taos.llm.retry import RetryPolicy
from taos.llm.transports import anthropic_messages
from taos.llm.transports.openai_chat import OpenAIChatTransport
from taos.llm.types import (
    CompletionRequest,
    Message,
    PermanentLlmError,
    ToolCall,
    ToolSpec,
    TransientLlmError,
    Usage,
)

API_KEY = "sk-openai-test-KEY-must-not-leak-987654321"
ECHO = ToolSpec(
    name="echo",
    description="Echo text back",
    parameters={"type": "object", "properties": {"text": {"type": "string"}}},
)
Handler = Callable[[httpx.Request], httpx.Response]


def _transport(handler: Handler, base_url: str | None = None) -> OpenAIChatTransport:
    return OpenAIChatTransport(
        get_provider("openai_compat"),
        api_key=API_KEY,
        base_url=base_url,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_policy=RetryPolicy(max_attempts=3, base_delay=0, max_delay=0),
        sleep=lambda _s: None,
    )


def _request(**overrides: Any) -> CompletionRequest:
    values: dict[str, Any] = {
        "model": "gpt-test",
        "system": "You are TAOS.",
        "messages": (Message(role="user", content="hi"),),
        "tools": (ECHO,),
        "max_tokens": 256,
    }
    values.update(overrides)
    return CompletionRequest(**values)


def _choice(message: dict[str, Any], finish: str = "stop") -> dict[str, Any]:
    return {
        "model": "gpt-test",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": 20,
            "completion_tokens": 4,
            "prompt_tokens_details": {"cached_tokens": 15},
        },
    }


TEXT = _choice({"role": "assistant", "content": "Hello"})


def _capture() -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=TEXT)

    return handler, seen


def test_request_shape() -> None:
    handler, seen = _capture()

    _transport(handler).complete(_request())

    request = seen[0]
    body = json.loads(request.content)
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert body["model"] == "gpt-test"
    assert body["max_tokens"] == 256
    assert body["messages"] == [
        {"role": "system", "content": "You are TAOS."},
        {"role": "user", "content": "hi"},
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "echo",
                "description": "Echo text back",
                "parameters": dict(ECHO.parameters),
            },
        }
    ]


def test_base_url_override() -> None:
    handler, seen = _capture()

    _transport(handler, base_url="http://localhost:8080/").complete(_request(tools=()))

    assert str(seen[0].url) == "http://localhost:8080/v1/chat/completions"
    assert "tools" not in json.loads(seen[0].content)


def test_tool_history_conversion() -> None:
    handler, seen = _capture()
    history = (
        Message(role="user", content="go"),
        Message(
            role="assistant",
            content="",
            tool_calls=(ToolCall(id="c1", name="echo", arguments={"text": "a"}),),
        ),
        Message(role="tool", content='{"ok": true}', tool_call_id="c1"),
    )

    _transport(handler).complete(_request(messages=history))

    messages = json.loads(seen[0].content)["messages"]
    assert messages[2] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "echo", "arguments": '{"text": "a"}'},
            }
        ],
    }
    assert messages[3] == {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'}


def test_text_response() -> None:
    response = _transport(lambda _r: httpx.Response(200, json=TEXT)).complete(_request())

    assert response.content == "Hello"
    assert response.finish_reason == "stop"
    assert response.usage == Usage(input_tokens=20, output_tokens=4, cache_read_tokens=15)


def test_tool_call_response_parses_json_arguments() -> None:
    body = _choice(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c9",
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text": "hi"}'},
                }
            ],
        },
        finish="tool_calls",
    )

    response = _transport(lambda _r: httpx.Response(200, json=body)).complete(_request())

    assert response.finish_reason == "tool_calls"
    assert response.content == ""
    assert response.tool_calls == (ToolCall(id="c9", name="echo", arguments={"text": "hi"}),)


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", '"text"'])
def test_invalid_tool_arguments_become_parse_errors(arguments: str) -> None:
    body = _choice(
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": arguments},
                }
            ],
        },
        finish="tool_calls",
    )

    response = _transport(lambda _r: httpx.Response(200, json=body)).complete(_request())

    call = response.tool_calls[0]
    assert call.parse_error is not None
    assert dict(call.arguments) == {}


def test_empty_arguments_string_means_no_arguments() -> None:
    body = _choice(
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "echo", "arguments": ""}}
            ],
        },
        finish="tool_calls",
    )

    call = _transport(lambda _r: httpx.Response(200, json=body)).complete(_request()).tool_calls[0]

    assert call.parse_error is None
    assert dict(call.arguments) == {}


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("stop", "stop"),
        ("tool_calls", "tool_calls"),
        ("length", "length"),
        ("content_filter", "error"),
        (None, "error"),
    ],
)
def test_finish_reason_mapping(finish: str | None, expected: str) -> None:
    body = _choice({"role": "assistant", "content": "x"}, finish=finish)  # type: ignore[arg-type]

    response = _transport(lambda _r: httpx.Response(200, json=body)).complete(_request())

    assert response.finish_reason == expected


def test_reasoning_content_is_kept() -> None:
    body = _choice({"role": "assistant", "content": "x", "reasoning_content": "thinking"})

    response = _transport(lambda _r: httpx.Response(200, json=body)).complete(_request())

    assert response.reasoning == "thinking"


@pytest.mark.parametrize("body", [{"choices": []}, {"choices": "x"}, {"choices": [{"message": 1}]}])
def test_malformed_response(body: object) -> None:
    with pytest.raises(PermanentLlmError, match="malformed"):
        _transport(lambda _r: httpx.Response(200, json=body)).complete(_request())


def test_errors_are_classified_and_scrubbed() -> None:
    body = {"error": {"type": "invalid_api_key", "message": f"Incorrect key {API_KEY}"}}

    with pytest.raises(PermanentLlmError) as exc_info:
        _transport(lambda _r: httpx.Response(401, json=body)).complete(_request())
    assert API_KEY not in str(exc_info.value)
    assert repr(_transport(lambda _r: httpx.Response(200, json=TEXT))).count(API_KEY) == 0

    with pytest.raises(TransientLlmError):
        _transport(lambda _r: httpx.Response(503, json={})).complete(_request())


def test_equivalent_inputs_normalise_equally_across_transports() -> None:
    openai_body = _choice(
        {
            "role": "assistant",
            "content": "Calling.",
            "tool_calls": [
                {
                    "id": "t1",
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text": "x"}'},
                }
            ],
        },
        finish="tool_calls",
    )
    anthropic_body = {
        "model": "gpt-test",
        "stop_reason": "tool_use",
        "content": [
            {"type": "text", "text": "Calling."},
            {"type": "tool_use", "id": "t1", "name": "echo", "input": {"text": "x"}},
        ],
        "usage": {"input_tokens": 20, "output_tokens": 4, "cache_read_input_tokens": 15},
    }

    from_openai = _transport(lambda _r: httpx.Response(200, json=openai_body)).complete(_request())
    from_anthropic = anthropic_messages.parse_response(anthropic_body)

    assert from_openai == from_anthropic


def test_payload_asks_for_a_single_json_reply() -> None:
    # 9router (B25) mengirim SSE bila `stream` tidak disebut; transport ini membaca satu JSON.
    request = CompletionRequest(model="cc/claude-sonnet-5-5", system="s", messages=(),
                                tools=(), max_tokens=10)  # fmt: skip

    payload = _transport(lambda _r: httpx.Response(500)).build_payload(request)

    assert payload["stream"] is False
