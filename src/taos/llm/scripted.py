"""Klien model berskrip untuk test dan `taos chat --provider-script` (tanpa jaringan)."""

import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import cast

from taos.llm.types import (
    FinishReason,
    LlmResult,
    Message,
    NormalizedResponse,
    PermanentLlmError,
    ToolCall,
    ToolSpec,
    Usage,
)


class ScriptedModelClient:
    """Mengembalikan respons dari daftar secara berurutan dan merekam setiap permintaan."""

    def __init__(self, responses: Sequence[NormalizedResponse], *, model: str = "scripted") -> None:
        self._responses = list(responses)
        self._model = model
        self.calls: list[dict[str, object]] = []

    @classmethod
    def from_file(cls, path: Path) -> "ScriptedModelClient":
        raw: object = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("provider script must be a JSON list of responses")
        items = cast("list[dict[str, object]]", raw)
        return cls([response_from_json(item) for item in items])

    def complete(
        self,
        *,
        system: str,
        messages: tuple[Message, ...],
        tools: tuple[ToolSpec, ...] = (),
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LlmResult:
        self.calls.append({"system": system, "messages": messages, "tools": tools, "model": model})
        if not self._responses:
            raise PermanentLlmError("provider script exhausted")
        response = self._responses.pop(0)
        return LlmResult(
            response=response,
            provider="scripted",
            model=model or self._model,
            cost_usd=Decimal(0),
            priced=False,
        )


def response_from_json(item: dict[str, object]) -> NormalizedResponse:
    raw_calls = cast("list[dict[str, object]]", item.get("tool_calls") or [])
    calls = tuple(
        ToolCall(
            id=str(call["id"]),
            name=str(call["name"]),
            arguments=cast("dict[str, object]", call.get("arguments") or {}),
        )
        for call in raw_calls
    )
    default_finish: FinishReason = "tool_calls" if calls else "stop"
    usage = cast("dict[str, int]", item.get("usage") or {})
    return NormalizedResponse(
        content=str(item.get("content", "")),
        tool_calls=calls,
        finish_reason=cast("FinishReason", item.get("finish_reason", default_finish)),
        usage=Usage(usage.get("input_tokens", 0), usage.get("output_tokens", 0)),
        model=str(item.get("model", "scripted")),
    )
