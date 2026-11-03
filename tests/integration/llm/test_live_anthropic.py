"""Smoke test ke API Anthropic asli. Hanya jalan jika TAOS_LIVE_LLM_TEST=1 dan
ANTHROPIC_API_KEY diset di environment; selalu dilewati di CI."""

import os

import pytest

from taos.llm.providers import get_provider
from taos.llm.transports.anthropic_messages import AnthropicMessagesTransport
from taos.llm.types import CompletionRequest, Message

pytestmark = pytest.mark.skipif(
    os.environ.get("TAOS_LIVE_LLM_TEST") != "1" or not os.environ.get("ANTHROPIC_API_KEY"),
    reason="live LLM test disabled (set TAOS_LIVE_LLM_TEST=1 and ANTHROPIC_API_KEY)",
)


def test_live_completion() -> None:
    transport = AnthropicMessagesTransport(
        get_provider("anthropic"), api_key=os.environ["ANTHROPIC_API_KEY"]
    )

    response = transport.complete(
        CompletionRequest(
            model=os.environ.get("TAOS_LIVE_LLM_MODEL", "claude-haiku-5-5"),
            system="Reply with the single word: pong",
            messages=(Message(role="user", content="ping"),),
            max_tokens=16,
        )
    )

    assert response.finish_reason in {"stop", "length"}
    assert response.usage.input_tokens > 0
