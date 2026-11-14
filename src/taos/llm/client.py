"""`LlmClient`: memilih transport dan model, menjalankan fallback, dan menghitung biaya."""

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

import httpx

from taos.config.schema import ModelPrice, TaosConfig
from taos.config.secrets import Secrets
from taos.llm.pricing import cost_of
from taos.llm.providers import ProviderProfile, get_provider
from taos.llm.transports.anthropic_messages import AnthropicMessagesTransport
from taos.llm.transports.openai_chat import OpenAIChatTransport
from taos.llm.types import (
    CompletionRequest,
    LlmResult,
    Message,
    ToolSpec,
    TransientLlmError,
    Transport,
)
from taos.obs import activity

_log = logging.getLogger("taos.llm")
DEFAULT_MAX_TOKENS = 4096


@dataclass(frozen=True)
class Route:
    provider: str
    transport: Transport
    model: str


class LlmClient:
    def __init__(
        self,
        *,
        primary: Route,
        fallback: Route | None = None,
        aux: Mapping[str, str] | None = None,
        pricing: Mapping[str, ModelPrice] | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self._aux = MappingProxyType(dict(aux or {}))
        self._pricing = MappingProxyType(dict(pricing or {}))
        self._max_tokens = max_tokens

    def __repr__(self) -> str:
        backup = (
            f", fallback={self.fallback.provider}/{self.fallback.model}" if self.fallback else ""
        )
        return f"LlmClient(primary={self.primary.provider}/{self.primary.model}{backup})"

    @classmethod
    def from_config(
        cls,
        config: TaosConfig,
        secrets: Secrets,
        *,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> "LlmClient":
        llm = config.llm
        primary = Route(
            llm.provider,
            make_transport(get_provider(llm.provider), secrets, llm.base_url, http_client, sleep),
            llm.model,
        )
        fallback = None
        if llm.fallback is not None:
            profile = get_provider(llm.fallback.provider)
            transport = make_transport(profile, secrets, None, http_client, sleep)
            fallback = Route(llm.fallback.provider, transport, llm.fallback.model)
        return cls(primary=primary, fallback=fallback, aux=llm.aux, pricing=llm.pricing)

    def complete(
        self,
        *,
        system: str,
        messages: tuple[Message, ...],
        tools: tuple[ToolSpec, ...] = (),
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LlmResult:
        request = CompletionRequest(
            model=model or self.primary.model,
            system=system,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens or self._max_tokens,
        )
        try:
            return self._call(self.primary, request, fallback_used=False)
        except TransientLlmError as error:
            # Retry di dalam transport sudah habis; error permanen tidak dialihkan.
            if self.fallback is None:
                raise
            _log.warning(
                "primary LLM %s failed (%s); using fallback %s/%s",
                self.primary.provider,
                error,
                self.fallback.provider,
                self.fallback.model,
            )
            backup = CompletionRequest(
                model=self.fallback.model,
                system=request.system,
                messages=request.messages,
                tools=request.tools,
                max_tokens=request.max_tokens,
            )
            return self._call(self.fallback, backup, fallback_used=True)

    def call_aux(
        self,
        task: str,
        *,
        system: str,
        messages: tuple[Message, ...],
        max_tokens: int | None = None,
    ) -> LlmResult:
        """Tugas murah tanpa tool (ringkasan, klasifikasi); model dipilih dari `llm.aux`."""
        model = self._aux.get(task, self.primary.model)
        return self.complete(system=system, messages=messages, model=model, max_tokens=max_tokens)

    def _call(self, route: Route, request: CompletionRequest, *, fallback_used: bool) -> LlmResult:
        # Monitor Live: hanya tugas, model, perkiraan token, dan durasi; teks tidak pernah.
        with activity.span("llm", activity.current_task(), model=request.model,
                           prompt_tokens=_estimate_tokens(request)) as span:  # fmt: skip
            response = route.transport.complete(request)
            # Review L: telemetri tidak pernah mengubah panggilan sukses menjadi exception.
            usage = getattr(response, "usage", None)
            span.note(input_tokens=getattr(usage, "input_tokens", None),
                      output_tokens=getattr(usage, "output_tokens", None),
                      fallback=fallback_used)  # fmt: skip
        cost, priced = cost_of(response.usage, self._pricing.get(request.model))
        return LlmResult(
            response=response,
            provider=route.provider,
            model=request.model,
            cost_usd=cost,
            priced=priced,
            fallback_used=fallback_used,
        )


def _estimate_tokens(request: CompletionRequest) -> int:
    """Perkiraan kasar (4 karakter/token) untuk kartu "berpikir": tanpa tokenizer, murah."""
    chars = len(request.system) + sum(len(m.content) for m in request.messages)
    return chars // 4


def make_transport(
    profile: ProviderProfile,
    secrets: Secrets,
    base_url: str | None,
    http_client: httpx.Client | None,
    sleep: Callable[[float], None] | None,
) -> Transport:
    api_key = secrets.get(profile.secret_name)
    transport_cls = (
        AnthropicMessagesTransport if profile.wire == "anthropic_messages" else OpenAIChatTransport
    )
    return transport_cls(
        profile,
        api_key=api_key,
        base_url=base_url,
        client=http_client,
        sleep=sleep or time.sleep,
    )
