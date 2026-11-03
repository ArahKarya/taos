import logging
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from taos.config.schema import ModelPrice, TaosConfig
from taos.config.secrets import MissingSecretError, Secrets
from taos.llm.client import LlmClient, Route
from taos.llm.transports.anthropic_messages import AnthropicMessagesTransport
from taos.llm.transports.openai_chat import OpenAIChatTransport
from taos.llm.types import (
    CompletionRequest,
    Message,
    NormalizedResponse,
    PermanentLlmError,
    TransientLlmError,
    Usage,
)

USER = (Message(role="user", content="hi"),)


class FakeTransport:
    def __init__(self, *outcomes: NormalizedResponse | Exception) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[CompletionRequest] = []

    def complete(self, request: CompletionRequest) -> NormalizedResponse:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _response(text: str = "ok", tokens: int = 1_000_000) -> NormalizedResponse:
    return NormalizedResponse(
        content=text,
        tool_calls=(),
        finish_reason="stop",
        usage=Usage(input_tokens=tokens, output_tokens=0),
        model="m",
    )


PRICES = {"main": ModelPrice(input_per_mtok=Decimal("3"), output_per_mtok=Decimal("15"))}


def _client(
    primary: FakeTransport, fallback: FakeTransport | None = None, aux: dict[str, str] | None = None
) -> LlmClient:
    return LlmClient(
        primary=Route("anthropic", primary, "main"),
        fallback=Route("openai_compat", fallback, "backup") if fallback else None,
        aux=aux or {},
        pricing=PRICES,
        max_tokens=1000,
    )


def test_complete_returns_cost_and_route() -> None:
    primary = FakeTransport(_response())

    result = _client(primary).complete(system="S", messages=USER)

    assert result.response.content == "ok"
    assert result.provider == "anthropic"
    assert result.model == "main"
    assert result.cost_usd == Decimal("3")
    assert result.priced is True
    assert result.fallback_used is False
    assert primary.requests[0] == CompletionRequest(
        model="main", system="S", messages=USER, tools=(), max_tokens=1000
    )


def test_call_aux_uses_task_model() -> None:
    primary = FakeTransport(_response())

    result = _client(primary, aux={"summarize": "cheap"}).call_aux(
        "summarize", system="S", messages=USER
    )

    assert primary.requests[0].model == "cheap"
    assert primary.requests[0].tools == ()
    assert result.model == "cheap"
    assert result.priced is False  # tidak ada harga untuk "cheap"


def test_call_aux_unknown_task_uses_main_model() -> None:
    primary = FakeTransport(_response())

    _client(primary).call_aux("classify", system="S", messages=USER)

    assert primary.requests[0].model == "main"


def test_fallback_after_primary_exhausts_retries(caplog: pytest.LogCaptureFixture) -> None:
    primary = FakeTransport(TransientLlmError("503 after retries"))
    fallback = FakeTransport(_response("from backup"))

    with caplog.at_level(logging.WARNING, logger="taos.llm"):
        result = _client(primary, fallback).complete(system="S", messages=USER)

    assert result.response.content == "from backup"
    assert result.fallback_used is True
    assert result.provider == "openai_compat"
    assert fallback.requests[0].model == "backup"
    assert "fallback" in caplog.text


def test_no_fallback_on_permanent_error() -> None:
    primary = FakeTransport(PermanentLlmError("bad request", status=400))
    fallback = FakeTransport(_response())

    with pytest.raises(PermanentLlmError):
        _client(primary, fallback).complete(system="S", messages=USER)
    assert fallback.requests == []


def test_transient_error_without_fallback_is_raised() -> None:
    with pytest.raises(TransientLlmError):
        _client(FakeTransport(TransientLlmError("down"))).complete(system="S", messages=USER)


def test_from_config_builds_transports(tmp_path: Path) -> None:
    config = TaosConfig.model_validate(
        {"llm": {"fallback": {"provider": "openai_compat", "model": "gpt-x"}}}
    )
    secrets = Secrets({"ANTHROPIC_API_KEY": "k1-xxxxxxxx", "OPENAI_API_KEY": "k2-xxxxxxxx"})

    client = LlmClient.from_config(config, secrets, http_client=httpx.Client())

    assert isinstance(client.primary.transport, AnthropicMessagesTransport)
    assert client.primary.model == "claude-sonnet-5-5"
    assert client.fallback is not None
    assert isinstance(client.fallback.transport, OpenAIChatTransport)
    assert client.fallback.model == "gpt-x"
    assert "k1-xxxxxxxx" not in repr(client)


def test_from_config_requires_primary_key() -> None:
    with pytest.raises(MissingSecretError, match="ANTHROPIC_API_KEY"):
        LlmClient.from_config(TaosConfig(), Secrets.empty())
