"""Transport messages-API Anthropic.

Prompt sistem dan daftar tool beku per sesi (FR-CORE-07), jadi keduanya diberi penanda cache agar
prefiks yang sama dibaca dari cache provider di setiap panggilan.
"""

from collections.abc import Mapping

from taos.llm.transports._http import (
    HttpJsonTransport,
    JsonObject,
    as_list,
    as_object,
    as_str,
    as_tokens,
)
from taos.llm.types import (
    CompletionRequest,
    FinishReason,
    Message,
    NormalizedResponse,
    ToolCall,
    ToolSpec,
    Usage,
)

API_VERSION = "2023-06-01"
_CACHE = {"type": "ephemeral"}
_STOP_REASONS: Mapping[str, FinishReason] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "pause_turn": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
}


class AnthropicMessagesTransport(HttpJsonTransport):
    label = "Anthropic API"

    def endpoint(self) -> str:
        return "/v1/messages"

    def headers(self, api_key: str) -> dict[str, str]:
        return {
            "x-api-key": api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }

    def build_payload(self, request: CompletionRequest) -> JsonObject:
        return build_payload(request)

    def parse_body(self, body: object) -> NormalizedResponse:
        return parse_response(body)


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
    data = as_object(body, "response")
    texts: list[str] = []
    thoughts: list[str] = []
    calls: list[ToolCall] = []
    for raw in as_list(data.get("content"), "content"):
        block = as_object(raw, "content block")
        kind = block.get("type")
        if kind == "text":
            texts.append(as_str(block.get("text"), "text"))
        elif kind == "thinking":
            thoughts.append(as_str(block.get("thinking"), "thinking"))
        elif kind == "tool_use":
            calls.append(_tool_call(block))
    stop_reason = data.get("stop_reason")
    finish: FinishReason = (
        _STOP_REASONS.get(stop_reason, "error") if isinstance(stop_reason, str) else "error"
    )
    usage = as_object(data.get("usage", {}), "usage")
    return NormalizedResponse(
        content="".join(texts),
        tool_calls=tuple(calls),
        finish_reason=finish,
        usage=Usage(
            input_tokens=as_tokens(usage, "input_tokens"),
            output_tokens=as_tokens(usage, "output_tokens"),
            cache_read_tokens=as_tokens(usage, "cache_read_input_tokens"),
            cache_write_tokens=as_tokens(usage, "cache_creation_input_tokens"),
        ),
        model=str(data.get("model", "")),
        reasoning="".join(thoughts) or None,
    )


def _tool_call(block: Mapping[str, object]) -> ToolCall:
    return ToolCall(
        id=as_str(block.get("id"), "tool_use.id"),
        name=as_str(block.get("name"), "tool_use.name"),
        arguments=as_object(block.get("input"), "tool_use.input"),
    )
