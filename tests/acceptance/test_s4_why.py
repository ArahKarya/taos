"""S4 (PRD 4, F5-7 #94): "kenapa beli SOL tadi pagi?" dijawab dari journal.

Operator bertanya di Telegram; agent menelusuri journal (search_trades -> get_trade) dan menjawab
dengan alasan, sinyal, dan hasil trade itu. Memori trade juga menyisipkan ringkasan trade SOL
terakhir di pesan user. Model tiruan membaca hasil tool sungguhan (tanpa id yang dikarang).
"""

import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest

from taos.config.profile import init_profile
from taos.core.session_store import SessionStore
from taos.domain.types import OrderIntent
from taos.gateway.agent_chat import build_agent_factory
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import LlmResult, Message, NormalizedResponse, ToolCall, Usage
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.test_operator import FakeSource

D = Decimal
RATIONALE = "SOL broke the 4h range high with rising volume; RSI 58"
_ID = re.compile(r'"id":\s*"([0-9a-f-]{36})"')


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT, SOL/USDT]\n",
        encoding="utf-8",
    )
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


class JournalReader(ScriptedModelClient):
    """Agent tiruan: cari trade SOL, buka rantainya, lalu jawab dari isi hasil tool."""

    def __init__(self) -> None:
        super().__init__(())
        self.first_user_message = ""

    def complete(self, **kwargs: Any) -> LlmResult:  # type: ignore[override]
        messages: tuple[Message, ...] = kwargs["messages"]
        tools = [m for m in messages if m.role == "tool"]
        if not tools:
            self.first_user_message = next(m.content for m in messages if m.role == "user")
            return self._reply(_call("search_trades", query="SOL range high"))
        if len(tools) == 1:
            trade_id = _ID.search(tools[0].content)
            assert trade_id is not None, tools[0].content
            return self._reply(_call("get_trade", id=trade_id.group(1)))
        chain = tools[-1].content
        why = RATIONALE if RATIONALE in chain else "unknown"
        status = "FILLED" if "FILLED" in chain else "unknown"
        return self._reply(NormalizedResponse(
            f"We bought SOL because: {why}. The entry order was {status}.",
            (), "stop", Usage(1, 1), "m",
        ))  # fmt: skip

    def _reply(self, response: NormalizedResponse) -> LlmResult:
        return LlmResult(response, "scripted", "m", D(0), True)


def _call(name: str, **args: object) -> NormalizedResponse:
    call = ToolCall(f"call-{name}", name, args)
    return NormalizedResponse("", (call,), "tool_calls", Usage(1, 1), "m")


def test_s4_why_did_we_buy_sol(runtime: TradingRuntime) -> None:
    intent = OrderIntent(venue="paper", symbol="SOL/USDT", side="buy", type="market",
                         qty=D("0.1"), attached_stop_loss=D(97), rationale=RATIONALE)  # fmt: skip
    assert runtime.oms.submit(intent).accepted
    runtime.oms.sync()
    model = JournalReader()
    factory = build_agent_factory(runtime, runtime.config, model)
    store = SessionStore.open(runtime.paths.state_db)
    try:
        result = factory(store).run_turn("kenapa beli SOL tadi pagi?")
    finally:
        store.close()

    assert result.text == f"We bought SOL because: {RATIONALE}. The entry order was FILLED."
    names = [r.name for r in result.tool_results]
    assert names == ["search_trades", "get_trade"]
    assert all(r.status == "succeeded" for r in result.tool_results)
    # Memori trade (FR-MEM-03): ringkasan trade SOL terakhir ikut di pesan user, berpagar.
    assert "<memory-context>" in model.first_user_message
    assert "Recent SOL/USDT trades" in model.first_user_message
