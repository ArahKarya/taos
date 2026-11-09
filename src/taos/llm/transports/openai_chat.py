"""Transport chat-completions kompatibel OpenAI (OpenAI, OpenRouter, server lokal, dsb.)."""

import json
from collections.abc import Mapping
from typing import cast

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

_FINISH: Mapping[str, FinishReason] = {
    "stop": "stop",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "length": "length",
}


class OpenAIChatTransport(HttpJsonTransport):
    label = "OpenAI-compatible API"

    def endpoint(self) -> str:
        return "/v1/chat/completions"

    def headers(self, api_key: str) -> dict[str, str]:
        return {"authorization": f"Bearer {api_key}", "content-type": "application/json"}

    def build_payload(self, request: CompletionRequest) -> JsonObject:
        payload: JsonObject = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            # Eksplisit: sebagian server kompatibel (9router, B25) mengirim SSE bila tidak disebut.
            "stream": False,
            "messages": [
                {"role": "system", "content": request.system},
                *(_convert_message(m) for m in request.messages),
            ],
        }
        if request.tools:
            payload["tools"] = [_convert_tool(t) for t in request.tools]
        return payload

    def parse_body(self, body: object) -> NormalizedResponse:
        return parse_response(body)


def _convert_tool(tool: ToolSpec) -> JsonObject:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": dict(tool.parameters),
        },
    }


def _convert_message(message: Message) -> JsonObject:
    if message.role == "system":
        raise ValueError("system prompt goes in CompletionRequest.system, not in messages")
    if message.role == "tool":
        return {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
    if message.role == "assistant" and message.tool_calls:
        return {
            "role": "assistant",
            "content": message.content or None,
            "tool_calls": [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(dict(c.arguments))},
                }
                for c in message.tool_calls
            ],
        }
    return {"role": message.role, "content": message.content}


def parse_response(body: object) -> NormalizedResponse:
    data = as_object(body, "response")
    choices = as_list(data.get("choices"), "choices")
    if not choices:
        raise ValueError("choices is empty")
    choice = as_object(choices[0], "choice")
    message = as_object(choice.get("message"), "message")
    content = message.get("content")
    reasoning = message.get("reasoning_content")
    finish = choice.get("finish_reason")
    usage = as_object(data.get("usage", {}), "usage")
    details = usage.get("prompt_tokens_details")
    cached = (
        as_tokens(as_object(details, "prompt_tokens_details"), "cached_tokens") if details else 0
    )
    return NormalizedResponse(
        content=as_str(content, "content") if content is not None else "",
        tool_calls=tuple(
            _tool_call(raw) for raw in as_list(message.get("tool_calls", []), "tool_calls")
        ),
        finish_reason=_FINISH.get(finish, "error") if isinstance(finish, str) else "error",
        usage=Usage(
            input_tokens=as_tokens(usage, "prompt_tokens"),
            output_tokens=as_tokens(usage, "completion_tokens"),
            cache_read_tokens=cached,
        ),
        model=str(data.get("model", "")),
        reasoning=reasoning if isinstance(reasoning, str) and reasoning else None,
    )


def _tool_call(raw: object) -> ToolCall:
    call = as_object(raw, "tool_call")
    function = as_object(call.get("function"), "tool_call.function")
    call_id = as_str(call.get("id"), "tool_call.id")
    name = as_str(function.get("name"), "tool_call.function.name")
    text = function.get("arguments") or ""
    if not isinstance(text, str):
        raise TypeError("tool_call.function.arguments must be a string")
    if not text.strip():
        return ToolCall(id=call_id, name=name)
    try:
        arguments: object = json.loads(text)
    except json.JSONDecodeError as exc:
        return ToolCall(
            id=call_id, name=name, parse_error=f"arguments are not valid JSON: {exc.msg}"
        )
    if not isinstance(arguments, dict):
        return ToolCall(id=call_id, name=name, parse_error="arguments must be a JSON object")
    return ToolCall(id=call_id, name=name, arguments=cast("dict[str, object]", arguments))
