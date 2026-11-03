import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from taos.llm.providers import get_provider
from taos.llm.retry import RetryPolicy
from taos.llm.transports.anthropic_messages import AnthropicMessagesTransport
from taos.llm.types import (
    CompletionRequest,
    Message,
    PermanentLlmError,
    ToolCall,
    ToolSpec,
    TransientLlmError,
    Usage,
)

API_KEY = "sk-ant-test-KEY-must-not-leak-0123456789"
ECHO = ToolSpec(
    name="echo",
    description="Echo text back",
    parameters={"type": "object", "properties": {"text": {"type": "string"}}},
)
UTC_NOW = ToolSpec(name="utc_now", description="Current UTC time", parameters={"type": "object"})

Handler = Callable[[httpx.Request], httpx.Response]


def _transport(handler: Handler, policy: RetryPolicy | None = None) -> AnthropicMessagesTransport:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return AnthropicMessagesTransport(
        get_provider("anthropic"),
        api_key=API_KEY,
        client=client,
        retry_policy=policy or RetryPolicy(max_attempts=3, base_delay=0, max_delay=0),
        sleep=lambda _s: None,
    )


def _ok(body: dict[str, Any]) -> Handler:
    return lambda _request: httpx.Response(200, json=body)


def _request(**overrides: Any) -> CompletionRequest:
    values: dict[str, Any] = {
        "model": "claude-sonnet-5-5",
        "system": "You are TAOS.",
        "messages": (Message(role="user", content="hi"),),
        "tools": (ECHO,),
        "max_tokens": 1024,
    }
    values.update(overrides)
    return CompletionRequest(**values)


TEXT_RESPONSE: dict[str, Any] = {
    "id": "msg_1",
    "model": "claude-sonnet-5-5",
    "stop_reason": "end_turn",
    "content": [{"type": "text", "text": "Hello "}, {"type": "text", "text": "there"}],
    "usage": {
        "input_tokens": 12,
        "output_tokens": 5,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 7,
    },
}


# --- permintaan ----------------------------------------------------------------------------


def test_request_shape_headers_and_cache_markers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=TEXT_RESPONSE)

    _transport(handler).complete(_request(tools=(ECHO, UTC_NOW)))

    request = seen[0]
    body = json.loads(request.content)
    assert request.method == "POST"
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == API_KEY
    assert request.headers["anthropic-version"] == "2023-06-01"
    assert body["model"] == "claude-sonnet-5-5"
    assert body["max_tokens"] == 1024
    assert body["system"] == [
        {"type": "text", "text": "You are TAOS.", "cache_control": {"type": "ephemeral"}}
    ]
    assert [t["name"] for t in body["tools"]] == ["echo", "utc_now"]
    assert body["tools"][0]["input_schema"] == ECHO.parameters
    assert "cache_control" not in body["tools"][0]
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert body["messages"] == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]


def test_no_tools_key_when_no_tools() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=TEXT_RESPONSE)

    _transport(handler).complete(_request(tools=()))

    assert "tools" not in seen[0]


def test_tool_round_trip_conversion() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=TEXT_RESPONSE)

    history = (
        Message(role="user", content="echo twice"),
        Message(
            role="assistant",
            content="Sure.",
            tool_calls=(
                ToolCall(id="t1", name="echo", arguments={"text": "a"}),
                ToolCall(id="t2", name="echo", arguments={"text": "b"}),
            ),
        ),
        Message(role="tool", content='{"ok": true}', tool_call_id="t1"),
        Message(role="tool", content='{"ok": false}', tool_call_id="t2", is_error=True),
        Message(role="user", content="thanks"),
    )

    _transport(handler).complete(_request(messages=history))

    messages = seen[0]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[1]["content"] == [
        {"type": "text", "text": "Sure."},
        {"type": "tool_use", "id": "t1", "name": "echo", "input": {"text": "a"}},
        {"type": "tool_use", "id": "t2", "name": "echo", "input": {"text": "b"}},
    ]
    # Hasil tool berurutan dan pesan user sesudahnya digabung dalam satu giliran user.
    assert messages[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "t1", "content": '{"ok": true}', "is_error": False},
        {"type": "tool_result", "tool_use_id": "t2", "content": '{"ok": false}', "is_error": True},
        {"type": "text", "text": "thanks"},
    ]


def test_assistant_message_without_text_has_only_tool_blocks() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=TEXT_RESPONSE)

    history = (
        Message(role="user", content="go"),
        Message(
            role="assistant",
            content="",
            tool_calls=(ToolCall(id="t1", name="utc_now", arguments={}),),
        ),
        Message(role="tool", content="{}", tool_call_id="t1"),
    )

    _transport(handler).complete(_request(messages=history))

    assert seen[0]["messages"][1]["content"] == [
        {"type": "tool_use", "id": "t1", "name": "utc_now", "input": {}}
    ]


def test_system_role_in_messages_is_rejected() -> None:
    transport = _transport(_ok(TEXT_RESPONSE))

    with pytest.raises(ValueError, match="system"):
        transport.complete(_request(messages=(Message(role="system", content="x"),)))


# --- respons -------------------------------------------------------------------------------


def test_text_response_is_normalised() -> None:
    response = _transport(_ok(TEXT_RESPONSE)).complete(_request())

    assert response.content == "Hello there"
    assert response.tool_calls == ()
    assert response.finish_reason == "stop"
    assert response.model == "claude-sonnet-5-5"
    assert response.usage == Usage(12, 5, 100, 7)
    assert response.reasoning is None


def test_tool_use_response_is_normalised() -> None:
    body = {
        **TEXT_RESPONSE,
        "stop_reason": "tool_use",
        "content": [
            {"type": "thinking", "thinking": "need echo", "signature": "sig"},
            {"type": "text", "text": "Calling echo."},
            {"type": "tool_use", "id": "toolu_1", "name": "echo", "input": {"text": "hi"}},
        ],
    }

    response = _transport(_ok(body)).complete(_request())

    assert response.finish_reason == "tool_calls"
    assert response.content == "Calling echo."
    assert response.reasoning == "need echo"
    assert response.tool_calls == (ToolCall(id="toolu_1", name="echo", arguments={"text": "hi"}),)


@pytest.mark.parametrize(
    ("stop_reason", "expected"),
    [
        ("end_turn", "stop"),
        ("stop_sequence", "stop"),
        ("max_tokens", "length"),
        ("tool_use", "tool_calls"),
        ("refusal", "error"),
        ("something_new", "error"),
    ],
)
def test_stop_reason_mapping(stop_reason: str, expected: str) -> None:
    response = _transport(_ok({**TEXT_RESPONSE, "stop_reason": stop_reason})).complete(_request())

    assert response.finish_reason == expected


def test_missing_cache_usage_defaults_to_zero() -> None:
    body = {**TEXT_RESPONSE, "usage": {"input_tokens": 3, "output_tokens": 4}}

    response = _transport(_ok(body)).complete(_request())

    assert response.usage == Usage(3, 4, 0, 0)


@pytest.mark.parametrize(
    "body",
    [
        {"content": "not a list", "usage": {}},
        {"content": [{"type": "tool_use", "id": 5, "name": "echo", "input": {}}], "usage": {}},
        {"content": [{"type": "tool_use", "id": "t", "name": "echo", "input": []}], "usage": {}},
        {"content": [], "usage": {"input_tokens": "many"}},
        ["not", "an", "object"],
    ],
)
def test_malformed_response_is_a_permanent_error(body: object) -> None:
    transport = _transport(lambda _r: httpx.Response(200, json=body))

    with pytest.raises(PermanentLlmError, match="malformed"):
        transport.complete(_request())


def test_non_json_response_is_a_permanent_error() -> None:
    transport = _transport(lambda _r: httpx.Response(200, text="<html>oops</html>"))

    with pytest.raises(PermanentLlmError, match="malformed"):
        transport.complete(_request())


# --- error dan retry -----------------------------------------------------------------------


def _sequence(*responses: httpx.Response | Exception) -> tuple[Handler, list[int]]:
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        item = responses[len(calls) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    return handler, calls


@pytest.mark.parametrize("status", [429, 500, 502, 503, 529])
def test_transient_status_is_retried(status: int) -> None:
    handler, calls = _sequence(
        httpx.Response(status, json={}), httpx.Response(200, json=TEXT_RESPONSE)
    )

    response = _transport(handler).complete(_request())

    assert response.content == "Hello there"
    assert len(calls) == 2


def test_network_errors_are_retried() -> None:
    handler, calls = _sequence(
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.Response(200, json=TEXT_RESPONSE),
    )

    _transport(handler).complete(_request())

    assert len(calls) == 3


def test_retry_after_header_is_used() -> None:
    sleeps: list[float] = []
    handler, _ = _sequence(
        httpx.Response(429, headers={"retry-after": "4"}, json={}),
        httpx.Response(200, json=TEXT_RESPONSE),
    )
    transport = AnthropicMessagesTransport(
        get_provider("anthropic"),
        api_key=API_KEY,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )

    transport.complete(_request())

    assert sleeps == [4.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422])
def test_client_errors_are_not_retried(status: int) -> None:
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": "bad field"}}
    handler, calls = _sequence(httpx.Response(status, json=body), httpx.Response(200, json={}))

    with pytest.raises(PermanentLlmError, match="bad field") as exc_info:
        _transport(handler).complete(_request())

    assert exc_info.value.status == status
    assert len(calls) == 1


def test_gives_up_after_retries() -> None:
    handler, calls = _sequence(*[httpx.Response(503, json={}) for _ in range(5)])

    with pytest.raises(TransientLlmError, match="503"):
        _transport(handler).complete(_request())
    assert len(calls) == 3


# --- rahasia -------------------------------------------------------------------------------


def test_api_key_is_not_in_repr() -> None:
    transport = _transport(_ok(TEXT_RESPONSE))

    assert API_KEY not in repr(transport)
    assert API_KEY not in str(transport)


def test_api_key_echoed_by_server_is_scrubbed_from_errors() -> None:
    body = {"type": "error", "error": {"type": "authentication_error", "message": f"bad {API_KEY}"}}
    transport = _transport(lambda _r: httpx.Response(401, json=body))

    with pytest.raises(PermanentLlmError) as exc_info:
        transport.complete(_request())

    assert API_KEY not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


def test_api_key_is_scrubbed_from_network_errors() -> None:
    handler, _ = _sequence(*[httpx.ConnectError(f"failed with {API_KEY}") for _ in range(3)])

    with pytest.raises(TransientLlmError) as exc_info:
        _transport(handler).complete(_request())

    assert API_KEY not in str(exc_info.value)
    assert exc_info.value.__suppress_context__  # rantai httpx tidak ikut ditampilkan


def test_empty_api_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="API key"):
        AnthropicMessagesTransport(get_provider("anthropic"), api_key="")


def test_non_json_error_body_is_included_truncated() -> None:
    transport = _transport(lambda _r: httpx.Response(400, text="x" * 2000))

    with pytest.raises(PermanentLlmError) as exc_info:
        transport.complete(_request())

    assert len(str(exc_info.value)) < 600


@pytest.mark.parametrize("header", ["Wed, 21 Oct 2026 07:28:00 GMT", "-5"])
def test_unusable_retry_after_falls_back_to_backoff(header: str) -> None:
    sleeps: list[float] = []
    handler, _ = _sequence(
        httpx.Response(429, headers={"retry-after": header}, json={"other": 1}),
        httpx.Response(200, json=TEXT_RESPONSE),
    )
    transport = AnthropicMessagesTransport(
        get_provider("anthropic"),
        api_key=API_KEY,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_policy=RetryPolicy(jitter=0),
        sleep=sleeps.append,
    )

    transport.complete(_request())

    assert sleeps == [RetryPolicy().base_delay]


def test_unknown_content_blocks_are_ignored() -> None:
    body = {
        **TEXT_RESPONSE,
        "content": [{"type": "server_tool_use"}, {"type": "text", "text": "x"}],
    }

    assert _transport(_ok(body)).complete(_request()).content == "x"
