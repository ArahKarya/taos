"""Transport messages-API Anthropic di atas httpx.

Prompt sistem dan daftar tool beku per sesi (FR-CORE-07), jadi keduanya diberi penanda cache agar
prefiks yang sama dibaca dari cache provider di setiap panggilan.
"""

import json
import time
from collections.abc import Callable, Mapping
from http import HTTPStatus
from typing import Any, cast

import httpx

from taos.llm.providers import ProviderProfile
from taos.llm.retry import RetryPolicy, with_retry
from taos.llm.types import (
    CompletionRequest,
    FinishReason,
    Message,
    NormalizedResponse,
    PermanentLlmError,
    ToolCall,
    ToolSpec,
    TransientLlmError,
    Usage,
)
from taos.obs.logging import REDACTED, redact

API_VERSION = "2023-06-01"
_CACHE = {"type": "ephemeral"}
_TRANSIENT_STATUS = frozenset({408, 409, 425, 429, 529})
_STOP_REASONS: Mapping[str, FinishReason] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "pause_turn": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
}
_MAX_ERROR_TEXT = 500

JsonObject = dict[str, Any]


class AnthropicMessagesTransport:
    def __init__(  # noqa: PLR0913 - semua opsi keyword-only, dipakai untuk injeksi test
        self,
        profile: ProviderProfile,
        *,
        api_key: str,
        client: httpx.Client | None = None,
        timeout_s: float = 120.0,
        retry_policy: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError(f"API key for provider {profile.name!r} is empty")
        self._profile = profile
        self._api_key = api_key
        self._client = client or httpx.Client(timeout=timeout_s)
        self._retry = retry_policy or RetryPolicy()
        self._sleep = sleep

    def __repr__(self) -> str:
        return f"AnthropicMessagesTransport(provider={self._profile.name!r})"

    __str__ = __repr__

    def complete(self, request: CompletionRequest) -> NormalizedResponse:
        payload = build_payload(request)
        return with_retry(lambda: self._send(payload), self._retry, sleep=self._sleep)

    def _send(self, payload: JsonObject) -> NormalizedResponse:
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        url = f"{self._profile.base_url.rstrip('/')}/v1/messages"
        try:
            response = self._client.post(url, headers=headers, json=payload)
        except httpx.TransportError as exc:
            # `from None`: rantai exception httpx bisa memuat detail request.
            raise TransientLlmError(
                f"network error calling Anthropic API: {type(exc).__name__}: {self._scrub(exc)}"
            ) from None
        if response.status_code != HTTPStatus.OK:
            raise self._status_error(response)
        try:
            body: object = response.json()
        except ValueError:
            raise PermanentLlmError("malformed response from Anthropic API: not JSON") from None
        return parse_response(body)

    def _status_error(self, response: httpx.Response) -> TransientLlmError | PermanentLlmError:
        status = response.status_code
        detail = self._scrub(_error_detail(response))
        message = f"Anthropic API returned {status}" + (f": {detail}" if detail else "")
        if status in _TRANSIENT_STATUS or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return TransientLlmError(message, retry_after=_retry_after(response))
        return PermanentLlmError(message, status=status)

    def _scrub(self, value: object) -> str:
        text = str(value).replace(self._api_key, REDACTED)
        return redact(text)[:_MAX_ERROR_TEXT]


# --- permintaan ----------------------------------------------------------------------------


def build_payload(request: CompletionRequest) -> JsonObject:
    payload: JsonObject = {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "system": [{"type": "text", "text": request.system, "cache_control": _CACHE}],
        "messages": convert_messages(request.messages),
    }
    if request.tools:
        payload["tools"] = _convert_tools(request.tools)
    return payload


def _convert_tools(tools: tuple[ToolSpec, ...]) -> list[JsonObject]:
    converted: list[JsonObject] = [
        {"name": t.name, "description": t.description, "input_schema": dict(t.parameters)}
        for t in tools
    ]
    # Satu penanda di tool terakhir meng-cache seluruh daftar tool.
    converted[-1]["cache_control"] = _CACHE
    return converted


def convert_messages(messages: tuple[Message, ...]) -> list[JsonObject]:
    """Konversi ke giliran user/assistant yang bergantian; hasil tool masuk ke giliran user."""
    turns: list[JsonObject] = []
    for message in messages:
        role, blocks = _message_blocks(message)
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})
    return turns


def _message_blocks(message: Message) -> tuple[str, list[JsonObject]]:
    if message.role == "system":
        raise ValueError("system prompt goes in CompletionRequest.system, not in messages")
    if message.role == "tool":
        block: JsonObject = {
            "type": "tool_result",
            "tool_use_id": message.tool_call_id,
            "content": message.content,
            "is_error": message.is_error,
        }
        return "user", [block]
    blocks: list[JsonObject] = []
    if message.content:
        blocks.append({"type": "text", "text": message.content})
    blocks.extend(
        {"type": "tool_use", "id": c.id, "name": c.name, "input": dict(c.arguments)}
        for c in message.tool_calls
    )
    return message.role, blocks


# --- respons -------------------------------------------------------------------------------


def parse_response(body: object) -> NormalizedResponse:
    try:
        return _parse(body)
    except (KeyError, TypeError, ValueError) as exc:
        raise PermanentLlmError(f"malformed response from Anthropic API: {exc}") from None


def _parse(body: object) -> NormalizedResponse:
    data = _object(body, "response")
    texts: list[str] = []
    thoughts: list[str] = []
    calls: list[ToolCall] = []
    for raw in _list(data.get("content"), "content"):
        block = _object(raw, "content block")
        kind = block.get("type")
        if kind == "text":
            texts.append(_str(block.get("text"), "text"))
        elif kind == "thinking":
            thoughts.append(_str(block.get("thinking"), "thinking"))
        elif kind == "tool_use":
            calls.append(_tool_call(block))
    stop_reason = data.get("stop_reason")
    return NormalizedResponse(
        content="".join(texts),
        tool_calls=tuple(calls),
        finish_reason=_STOP_REASONS.get(stop_reason, "error")
        if isinstance(stop_reason, str)
        else "error",
        usage=_usage(_object(data.get("usage", {}), "usage")),
        model=str(data.get("model", "")),
        reasoning="".join(thoughts) or None,
    )


def _tool_call(block: Mapping[str, object]) -> ToolCall:
    return ToolCall(
        id=_str(block.get("id"), "tool_use.id"),
        name=_str(block.get("name"), "tool_use.name"),
        arguments=_object(block.get("input"), "tool_use.input"),
    )


def _usage(raw: Mapping[str, object]) -> Usage:
    def tokens(key: str) -> int:
        value = raw.get(key, 0)
        if value is None:
            return 0
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"usage.{key} must be an integer")
        return value

    return Usage(
        input_tokens=tokens("input_tokens"),
        output_tokens=tokens("output_tokens"),
        cache_read_tokens=tokens("cache_read_input_tokens"),
        cache_write_tokens=tokens("cache_creation_input_tokens"),
    )


def _object(value: object, what: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError(f"{what} must be an object")
    return cast("dict[str, object]", value)


def _list(value: object, what: str) -> list[object]:
    if not isinstance(value, list):
        raise TypeError(f"{what} must be a list")
    return cast("list[object]", value)


def _str(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a string")
    return value


# --- error HTTP ----------------------------------------------------------------------------


def _error_detail(response: httpx.Response) -> str:
    try:
        body: object = response.json()
    except ValueError:
        return response.text[:_MAX_ERROR_TEXT]
    if isinstance(body, dict):
        error = cast("dict[str, object]", body).get("error")
        if isinstance(error, dict):
            fields = cast("dict[str, object]", error)
            return f"{fields.get('type', 'error')}: {fields.get('message', '')}"
    return json.dumps(body)[:_MAX_ERROR_TEXT] if body else ""


def _retry_after(response: httpx.Response) -> float | None:
    header = response.headers.get("retry-after")
    if header is None:
        return None
    try:
        seconds = float(header)
    except ValueError:
        return None  # format tanggal HTTP jarang dipakai; jatuh ke backoff biasa
    return seconds if seconds >= 0 else None
