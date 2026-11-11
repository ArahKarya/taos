"""F4-3 (#69): chat bebas ke agent lewat Telegram."""

import threading
import time
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest

from taos.config.profile import init_profile
from taos.config.schema import TaosConfig
from taos.gateway.agent_chat import AgentDesk, build_agent_factory
from taos.gateway.base import IncomingMessage, SendResult
from taos.gateway.commands import CommandRouter
from taos.gateway.telegram import TelegramError
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, Usage
from taos.oms.costs import LlmCostLedger
from taos.rpc.handlers import DaemonControl
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.gateway.fake_telegram import OPERATOR
from tests.integration.test_operator import FakeSource

D = Decimal


def say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    built = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield built
    built.close()


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.event = threading.Event()

    def send(self, chat: int, text: str) -> None:
        self.sent.append((chat, text))
        self.event.set()

    def wait(self, count: int) -> list[str]:
        deadline = time.monotonic() + 5
        while len(self.sent) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        return [text for _chat, text in self.sent]


def _desk(runtime: TradingRuntime, outbox: Outbox, *responses: NormalizedResponse,
          config: TaosConfig | None = None, **kw: Any) -> AgentDesk:  # fmt: skip
    cfg = config or runtime.config
    factory = build_agent_factory(runtime, cfg, ScriptedModelClient(responses))
    desk = AgentDesk(factory, outbox.send, runtime=runtime, config=cfg, **kw)
    desk.start()
    return desk


def _msg(text: str) -> IncomingMessage:
    return IncomingMessage(OPERATOR, OPERATOR, "private", text, int(time.time()))


def test_free_text_gets_the_agent_reply(runtime: TradingRuntime) -> None:
    outbox = Outbox()
    desk = _desk(runtime, outbox, say("BTC is flat today."))
    try:
        ack = desk.submit(_msg("how is BTC?"))
        replies = outbox.wait(1)
    finally:
        desk.stop()

    assert ack == "Thinking..."
    assert replies == ["BTC is flat today."]


def test_conversation_continues_until_new(runtime: TradingRuntime) -> None:
    outbox = Outbox()
    desk = _desk(runtime, outbox, say("one"), say("two"), say("three"))
    try:
        desk.submit(_msg("a"))
        outbox.wait(1)
        first = desk.session_of(OPERATOR)
        desk.submit(_msg("b"))
        outbox.wait(2)
        assert desk.session_of(OPERATOR) == first
        desk.reset(OPERATOR)
        desk.submit(_msg("c"))
        outbox.wait(3)
        assert desk.session_of(OPERATOR) not in {None, first}
    finally:
        desk.stop()


def test_default_tools_are_read_only(runtime: TradingRuntime) -> None:
    factory = build_agent_factory(runtime, runtime.config, ScriptedModelClient(()))
    from taos.core.session_store import SessionStore  # noqa: PLC0415

    store = SessionStore.open(runtime.paths.state_db)
    try:
        agent = factory(store)
        names = {tool.name for tool in agent._tools}  # pyright: ignore[reportPrivateUsage]
    finally:
        store.close()

    assert "propose_order" not in names
    assert "close_position" not in names
    assert names  # market/account/journal tersedia


def test_spent_budget_refuses_without_calling_the_model(runtime: TradingRuntime) -> None:
    LlmCostLedger.for_oms(runtime.oms).record(
        session_id="s", model="m", task="agent", input_tokens=1, output_tokens=1,
        cost_usd=D(25), priced=True,
    )  # fmt: skip
    outbox = Outbox()
    desk = _desk(runtime, outbox)  # tanpa respons: model dipanggil = error
    try:
        reply = desk.submit(_msg("hello"))
    finally:
        desk.stop()

    assert reply is not None
    assert "LLM budget" in reply
    assert outbox.sent == []


def test_queue_is_bounded(runtime: TradingRuntime) -> None:
    outbox = Outbox()
    desk = _desk(runtime, outbox, max_queue=1)  # worker tidak distart ulang: antrian penuh
    desk.stop()

    first = desk.submit(_msg("a"))
    second = desk.submit(_msg("b"))

    assert first == "Thinking..."
    assert second is not None
    assert "busy" in second.lower()


def test_kill_interrupts_the_running_turn(runtime: TradingRuntime) -> None:
    calls: list[str] = []

    class Desk:
        def submit(self, message: IncomingMessage) -> str:
            return "Thinking..."

        def interrupt(self, reason: str) -> None:
            calls.append(reason)

        def reset(self, chat: int) -> None:
            calls.append(f"reset {chat}")

    router = CommandRouter(DaemonControl(runtime), runtime.paths, allowed_user_ids=(OPERATOR,),
                           desk=Desk())  # type: ignore[arg-type]  # fmt: skip

    router.handle(_msg("/kill"))
    reply = router.handle(_msg("/new"))

    assert calls[0].startswith("kill")
    assert calls[1] == f"reset {OPERATOR}"
    assert reply is not None
    assert "new conversation" in reply.lower()
    assert router.handle(_msg("hello")) == "Thinking..."


# --- dibangunkan mode monitor (#71, FR-SCH-03) ------------------------------------------------


def test_monitor_wake_runs_a_turn_and_replies_to_the_operator(runtime: TradingRuntime) -> None:
    outbox = Outbox()
    desk = _desk(runtime, outbox, say("BTC fell 3%; the stop is still in place."))
    try:
        reason = desk.wake(OPERATOR, "[Automatic wake-up by monitor 'btc'] BTC -3%")
        replies = outbox.wait(1)
    finally:
        desk.stop()

    assert reason is None
    assert replies == ["BTC fell 3%; the stop is still in place."]


def test_monitor_wake_respects_the_llm_budget(runtime: TradingRuntime) -> None:
    LlmCostLedger.for_oms(runtime.oms).record(
        session_id="s", model="m", task="agent", input_tokens=1, output_tokens=1,
        cost_usd=D(25), priced=True,
    )  # fmt: skip
    outbox = Outbox()
    desk = _desk(runtime, outbox)
    try:
        reason = desk.wake(OPERATOR, "wake")
    finally:
        desk.stop()

    assert reason is not None
    assert "LLM budget" in reason
    assert outbox.sent == []


def test_monitor_wake_when_busy(runtime: TradingRuntime) -> None:
    desk = _desk(runtime, Outbox(), max_queue=1)
    desk.stop()
    desk.wake(OPERATOR, "a")

    assert desk.wake(OPERATOR, "b") == "agent busy"


def test_desk_calls_after_turn_for_background_review(runtime: TradingRuntime) -> None:
    outbox = Outbox()
    turns: list[int] = []
    cfg = runtime.config
    factory = build_agent_factory(runtime, cfg, ScriptedModelClient((say("a"), say("b"))))
    desk = AgentDesk(factory, outbox.send, runtime=runtime, config=cfg,
                     after_turn=lambda: turns.append(1))  # fmt: skip
    desk.start()
    try:
        desk.submit(_msg("one"))
        desk.submit(_msg("two"))
        outbox.wait(2)
    finally:
        desk.stop()

    assert len(turns) == 2


def test_new_ends_the_old_session_through_the_memory_hooks(
    runtime: TradingRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    from taos.memory.provider import TradeMemoryProvider  # noqa: PLC0415

    events: list[tuple[str, str]] = []
    monkeypatch.setattr(TradeMemoryProvider, "sync_turn",
                        lambda _self, user, _reply: events.append(("sync", user)))  # fmt: skip
    monkeypatch.setattr(TradeMemoryProvider, "on_session_end",
                        lambda _self, sid: events.append(("end", sid)))  # fmt: skip
    outbox = Outbox()
    desk = _desk(runtime, outbox, say("one"), say("two"))
    try:
        desk.submit(_msg("a"))
        outbox.wait(1)
        first = desk.session_of(OPERATOR)
        desk.reset(OPERATOR)
        desk.submit(_msg("b"))
        outbox.wait(2)
        second = desk.session_of(OPERATOR)
    finally:
        desk.stop()

    assert first is not None
    assert second is not None
    assert events == [("sync", "a"), ("end", first), ("sync", "b"), ("end", second)]


# --- placeholder diedit menjadi jawaban (FR-GW-01 edit_message) -------------------------------


class Channel:
    """Adapter tiruan: send mengembalikan id pesan, edit bisa dibuat gagal."""

    def __init__(self, *, fail_send: bool = False, fail_edit: bool = False) -> None:
        self.sent: list[tuple[int, str]] = []
        self.edits: list[tuple[int, int, str]] = []
        self._fail_send = fail_send
        self._fail_edit = fail_edit

    def send(self, chat_id: int, text: str) -> SendResult:
        if self._fail_send:
            raise TelegramError("sendMessage: ConnectError")
        self.sent.append((chat_id, text))
        return SendResult(message_id=len(self.sent))

    def edit_message(self, chat_id: int, message_id: int, text: str) -> None:
        if self._fail_edit:
            raise TelegramError("editMessageText: HTTP 400 message to edit not found", status=400)
        self.edits.append((chat_id, message_id, text))


def _wait_for(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.02)


def test_placeholder_is_edited_into_the_answer(runtime: TradingRuntime) -> None:
    outbox, channel = Outbox(), Channel()
    desk = _desk(runtime, outbox, say("BTC is flat today."), placeholder=channel)
    try:
        ack = desk.submit(_msg("how is BTC?"))
        _wait_for(lambda: bool(channel.edits))
    finally:
        desk.stop()

    assert ack is None  # placeholder sudah dikirim desk; router tidak membalas lagi
    assert channel.sent == [(OPERATOR, "Thinking...")]
    assert channel.edits == [(OPERATOR, 1, "BTC is flat today.")]
    assert outbox.sent == []


def test_failed_edit_falls_back_to_a_new_message(runtime: TradingRuntime) -> None:
    outbox, channel = Outbox(), Channel(fail_edit=True)
    desk = _desk(runtime, outbox, say("BTC is flat today."), placeholder=channel)
    try:
        desk.submit(_msg("how is BTC?"))
        replies = outbox.wait(1)
    finally:
        desk.stop()

    assert channel.sent == [(OPERATOR, "Thinking...")]
    assert replies == ["BTC is flat today."]


def test_failed_placeholder_keeps_the_old_reply_path(runtime: TradingRuntime) -> None:
    outbox, channel = Outbox(), Channel(fail_send=True)
    desk = _desk(runtime, outbox, say("BTC is flat today."), placeholder=channel)
    try:
        ack = desk.submit(_msg("how is BTC?"))
        replies = outbox.wait(1)
    finally:
        desk.stop()

    assert ack == "Thinking..."  # router mengirimnya seperti sebelum edit_message ada
    assert replies == ["BTC is flat today."]
    assert channel.edits == []


def test_monitor_wake_never_edits(runtime: TradingRuntime) -> None:
    outbox, channel = Outbox(), Channel()
    desk = _desk(runtime, outbox, say("BTC fell."), placeholder=channel)
    try:
        desk.wake(OPERATOR, "wake")
        replies = outbox.wait(1)
    finally:
        desk.stop()

    assert replies == ["BTC fell."]
    assert channel.sent == []
    assert channel.edits == []
