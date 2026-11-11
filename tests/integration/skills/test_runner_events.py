"""Sumber `event` di runner (B52): fail-closed, kedaluwarsa, dan tidak pernah menyentuh ukuran,
stop, atau jalur Risk Engine -> OMS."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.skills.events import EventRequest, EventView
from taos.skills.schema import EmaCross, EventSignal
from tests.integration.oms.stack import SYMBOL, Stack, make_stack
from tests.integration.skills.test_runner import ScriptedMarket, _runner, example

D = Decimal
NOW = datetime(2026, 11, 11, 12, tzinfo=UTC)
EMA = EmaCross(type="ema_cross", fast=20, slow=50)
SOURCES = [{"channel": "rss", "url": "https://feeds.example.org/news.xml"}]


def event(role: str = "filter") -> EventSignal:
    return EventSignal.model_validate({"type": "event", "role": role, "sources": SOURCES})


def view(**kw: object) -> EventView:
    base: dict[str, object] = {
        "event_id": "e1", "bias": "bullish", "confidence": D("0.9"),
        "classified_at": NOW - timedelta(minutes=1), "expires_at": NOW + timedelta(hours=1),
        "source_ids": ("s1",),
    }  # fmt: skip
    base.update(kw)
    return EventView(**base)  # type: ignore[arg-type]


class Provider:
    def __init__(self, answer: EventView | str | Exception) -> None:
        self.answer = answer
        self.requests: list[EventRequest] = []

    def current(self, request: EventRequest) -> EventView | str:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def run_once(stack: Stack, signals: tuple[object, ...], provider: Provider | None) -> object:
    strategy = example(signals=signals)
    kw = {} if provider is None else {"events": provider}
    runner = _runner(stack, strategy, ScriptedMarket(stack), **kw)
    [step] = runner.run_strategy(strategy, runner.strategy_ids[strategy.spec.name], now=NOW)
    return step


def intents(stack: Stack) -> int:
    return stack.conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0]


def test_without_an_event_provider_the_strategy_does_not_enter(stack: Stack) -> None:
    step = run_once(stack, (EMA, event()), None)
    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert "event inactive" in step.detail  # type: ignore[attr-defined]
    assert intents(stack) == 0


@pytest.mark.parametrize(
    "answer",
    [
        "no LLM key; the event source is inactive",
        "LLM budget for today is used up",
        RuntimeError("provider exploded"),
    ],
)
def test_inactive_or_failing_source_blocks_entries(stack: Stack, answer: object) -> None:
    step = run_once(stack, (EMA, event()), Provider(answer))  # type: ignore[arg-type]
    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert intents(stack) == 0


def test_expired_event_never_trades(stack: Stack) -> None:
    stale = view(classified_at=NOW - timedelta(hours=3), expires_at=NOW - timedelta(seconds=1))
    for role in ("filter", "trigger"):
        signals = (EMA, event(role)) if role == "filter" else (event(role),)
        step = run_once(stack, signals, Provider(stale))
        assert step.status in {"ignored", "no_signal"}, step  # type: ignore[attr-defined]
        assert "expired" in step.detail  # type: ignore[attr-defined]
    assert intents(stack) == 0


def test_bearish_filter_blocks_a_long_entry(stack: Stack) -> None:
    step = run_once(stack, (EMA, event()), Provider(view(bias="bearish")))
    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert intents(stack) == 0


def test_provider_sees_strategy_symbol_and_clock(stack: Stack) -> None:
    provider = Provider(view())
    run_once(stack, (EMA, event()), provider)
    [request] = provider.requests
    assert (request.strategy, request.symbol, request.now) == ("ema-trend-4h", SYMBOL, NOW)
    assert request.strategy_id


def _entry(stack: Stack) -> tuple[Decimal, Decimal, int]:
    row = stack.conn.execute(
        "SELECT i.qty, i.attached_stop_loss, (SELECT COUNT(*) FROM risk_decisions d"
        " WHERE d.intent_id = i.id) FROM order_intents i"
    ).fetchone()
    return D(row[0]), D(row[1]), row[2]


def test_event_cannot_change_size_or_stop_and_goes_through_risk(tmp_path: Path) -> None:
    (tmp_path / "plain").mkdir()
    (tmp_path / "event").mkdir()
    plain = make_stack(tmp_path / "plain")
    with_event = make_stack(tmp_path / "event")
    try:
        assert run_once(plain, (EMA,), None).status == "submitted"  # type: ignore[attr-defined]
        loud = view(confidence=D(1), source_ids=("s1", "s2"))
        assert run_once(with_event, (EMA, event()), Provider(loud)).status == "submitted"  # type: ignore[attr-defined]
        qty, stop, decisions = _entry(with_event)
        assert (qty, stop) == _entry(plain)[:2]  # ukuran dan stop sepenuhnya dari kode
        assert decisions == 1  # intent dinilai Risk Engine sebelum ke venue
    finally:
        plain.conn.close()
        with_event.conn.close()


def test_event_trigger_still_stops_at_the_kill_switch(stack: Stack) -> None:
    stack.killswitch.activate(mode="kill", trigger="test", actor="operator")
    step = run_once(stack, (event("trigger"),), Provider(view()))
    assert step.status == "rejected", step  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL) is None or (
        stack.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]
    )


def test_bullish_trigger_alone_can_enter_with_code_sizing(stack: Stack) -> None:
    step = run_once(stack, (event("trigger"),), Provider(view()))
    assert step.status == "submitted", step  # type: ignore[attr-defined]
