"""Tipe netral-provider untuk lapisan LLM. `core/` dan `tools/` hanya bergantung pada modul ini."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]
FinishReason = Literal["stop", "tool_calls", "length", "error"]


def _frozen_mapping(value: Mapping[str, object]) -> Mapping[str, object]:
    return MappingProxyType(dict(value))


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Mapping[str, object] = field(default_factory=dict[str, object])
    # Diisi transport jika argumen dari model tidak bisa diparse; loop mengubahnya jadi hasil-error.
    parse_error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "arguments", _frozen_mapping(self.arguments))


@dataclass(frozen=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    is_error: bool = False

    def __post_init__(self) -> None:
        if self.role == "tool" and not self.tool_call_id:
            raise ValueError("tool messages need a tool_call_id")
        if self.tool_calls and self.role != "assistant":
            raise ValueError("only assistant messages can carry tool_calls")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: Mapping[str, object]

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", _frozen_mapping(self.parameters))


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __post_init__(self) -> None:
        counts = (
            self.input_tokens,
            self.output_tokens,
            self.cache_read_tokens,
            self.cache_write_tokens,
        )
        if min(counts) < 0:
            raise ValueError("token counts cannot be negative")

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )


@dataclass(frozen=True)
class NormalizedResponse:
    content: str
    tool_calls: tuple[ToolCall, ...]
    finish_reason: FinishReason
    usage: Usage
    model: str
    reasoning: str | None = None


@dataclass(frozen=True)
class CompletionRequest:
    model: str
    system: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    max_tokens: int = 4096


class Transport(Protocol):
    def complete(self, request: CompletionRequest) -> NormalizedResponse: ...


@dataclass(frozen=True)
class LlmResult:
    """Respons model beserta rute dan biayanya, untuk dicatat ke `model_usage`."""

    response: NormalizedResponse
    provider: str
    model: str
    cost_usd: Decimal
    priced: bool
    fallback_used: bool = False


class ModelClient(Protocol):
    """Yang dibutuhkan agent loop dari lapisan LLM; diimplementasi `LlmClient` dan klien uji."""

    def complete(
        self,
        *,
        system: str,
        messages: tuple[Message, ...],
        tools: tuple[ToolSpec, ...] = (),
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LlmResult: ...


class LlmError(Exception):
    """Kegagalan memanggil model. Pesannya sudah bersih dari kunci API."""


class TransientLlmError(LlmError):
    """Boleh dicoba ulang: rate limit, 5xx, timeout, koneksi putus."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class PermanentLlmError(LlmError):
    """Tidak boleh dicoba ulang: permintaan salah, autentikasi, respons rusak."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
