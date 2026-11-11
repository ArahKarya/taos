"""Sumber `event` di runner (B52, diperbarui): hanya MENGONFIRMASI pemicu script, fail-closed,
kedaluwarsa, tidak pernah memaksa keluar, tidak pernah menyentuh ukuran/stop atau jalur Risk
Engine -> OMS, dan model hanya dipanggil saat masuk benar-benar mungkin."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.skills.events import EventRequest, EventView
from taos.skills.schema import EmaCross, EventSignal
from tests.integration.oms.stack import SYMBOL, Stack, make_stack
from tests.integration.skills.test_runner import (
    BASE,
    CROSS_DOWN,
    CROSS_UP,
    ScriptedMarket,
    _runner,
    example,
)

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


def run_once(
    stack: Stack,
    signals: tuple[object, ...],
    provider: Provider | None,
    closes: list[Decimal] | None = None,
    **spec: object,
) -> object:
    strategy = example(signals=signals, **spec)
    kw = {} if provider is None else {"events": provider}
    market = ScriptedMarket(stack, list(closes or CROSS_UP))
    runner = _runner(stack, strategy, market, **kw)
    [step] = runner.run_strategy(strategy, runner.strategy_ids[strategy.spec.name], now=NOW)
    return step


def intents(stack: Stack) -> int:
    return stack.conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0]


def test_without_an_event_provider_the_strategy_does_not_enter(stack: Stack) -> None:
    step = run_once(stack, (EMA, event()), None)
    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert "event inactive" in step.detail  # type: ignore[attr-defined]
    assert intents(stack) == 0


@pytest.mark.parametrize("role", ["filter", "trigger"])
@pytest.mark.parametrize(
    "answer",
    [
        "no LLM key; the event source is inactive",
        "LLM budget for today is used up",
        RuntimeError("provider exploded"),
        view(bias="bearish"),
        view(bias="neutral"),
        view(classified_at=NOW - timedelta(hours=3), expires_at=NOW - timedelta(seconds=1)),
    ],
)
def test_script_long_without_bullish_confirmation_never_enters(
    stack: Stack, answer: object, role: str
) -> None:
    step = run_once(stack, (EMA, event(role)), Provider(answer))  # type: ignore[arg-type]
    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert intents(stack) == 0


def test_expired_event_is_named_in_the_reason(stack: Stack) -> None:
    stale = view(classified_at=NOW - timedelta(hours=3), expires_at=NOW - timedelta(seconds=1))
    step = run_once(stack, (EMA, event()), Provider(stale))
    assert "expired" in step.detail  # type: ignore[attr-defined]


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


@pytest.mark.parametrize("role", ["filter", "trigger"])
def test_script_long_plus_bullish_event_enters_with_code_size_and_stop(
    tmp_path: Path, role: str
) -> None:
    (tmp_path / "plain").mkdir()
    (tmp_path / "event").mkdir()
    plain = make_stack(tmp_path / "plain")
    with_event = make_stack(tmp_path / "event")
    try:
        assert run_once(plain, (EMA,), None).status == "submitted"  # type: ignore[attr-defined]
        loud = view(confidence=D(1), source_ids=("s1", "s2"))
        step = run_once(with_event, (EMA, event(role)), Provider(loud))
        assert step.status == "submitted", step  # type: ignore[attr-defined]
        qty, stop, decisions = _entry(with_event)
        assert (qty, stop) == _entry(plain)[:2]  # ukuran dan stop sepenuhnya dari kode
        assert decisions == 1  # intent dinilai Risk Engine sebelum ke venue
    finally:
        plain.conn.close()
        with_event.conn.close()


def test_confirmed_entry_still_stops_at_the_kill_switch(stack: Stack) -> None:
    stack.killswitch.activate(mode="kill", trigger="test", actor="operator")
    step = run_once(stack, (EMA, event("trigger")), Provider(view()))
    assert step.status == "rejected", step  # type: ignore[attr-defined]


@pytest.fixture
def perp(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path, perp=True)
    yield built
    built.conn.close()


@pytest.mark.parametrize("role", ["filter", "trigger"])
def test_event_alone_never_opens_a_short(perp: Stack, role: str) -> None:
    """Tanpa sinyal script, event bearish tidak membuka short (dan model tidak dipanggil)."""
    provider = Provider(view(bias="bearish"))
    step = run_once(perp, (EMA, event(role)), provider, list(BASE), sides="both")
    assert step.status == "no_signal", step  # type: ignore[attr-defined]
    assert intents(perp) == 0
    assert provider.requests == []


def test_short_needs_script_bearish_and_event_bearish(perp: Stack) -> None:
    bullish = run_once(perp, (EMA, event()), Provider(view()), list(CROSS_DOWN), sides="both")
    assert bullish.status == "ignored", bullish  # type: ignore[attr-defined]
    bearish = run_once(perp, (EMA, event()), Provider(view(bias="bearish")), list(CROSS_DOWN),
                       sides="both")  # fmt: skip
    assert bearish.status == "submitted", bearish  # type: ignore[attr-defined]
    assert perp.journal.position("paper", SYMBOL).qty < 0  # type: ignore[union-attr]


def test_no_model_call_without_a_script_signal(stack: Stack) -> None:
    provider = Provider(view())
    step = run_once(stack, (EMA, event()), provider, list(BASE))
    assert step.status == "no_signal", step  # type: ignore[attr-defined]
    assert provider.requests == []


def test_bearish_event_while_long_neither_exits_nor_calls_the_model(stack: Stack) -> None:
    strategy = example(signals=(EMA, event("trigger")))
    provider = Provider(view())
    market = ScriptedMarket(stack, list(CROSS_UP))
    runner = _runner(stack, strategy, market, events=provider)
    sid = runner.strategy_ids[strategy.spec.name]
    [entry] = runner.run_strategy(strategy, sid, now=NOW)
    assert entry.status == "submitted", entry  # type: ignore[attr-defined]

    provider.answer = view(bias="bearish", confidence=D(1))
    provider.requests.clear()
    market.closes = [*CROSS_UP, D("101.6")]  # candle baru, tanpa sinyal keluar script
    [step] = runner.run_strategy(strategy, sid, now=NOW + timedelta(hours=4))

    assert step.status in {"no_signal", "ignored"}, step  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL).qty > 0  # type: ignore[union-attr]
    assert provider.requests == []  # memegang posisi: hanya keluar yang relevan


def test_script_exit_still_works_while_the_event_is_bullish(stack: Stack) -> None:
    strategy = example(signals=(EMA, event()))
    provider = Provider(view())
    market = ScriptedMarket(stack, list(CROSS_UP))
    runner = _runner(stack, strategy, market, events=provider)
    sid = runner.strategy_ids[strategy.spec.name]
    runner.run_strategy(strategy, sid, now=NOW)
    market.closes = list(CROSS_DOWN)
    [step] = runner.run_strategy(strategy, sid, now=NOW + timedelta(hours=4))
    assert step.status == "submitted", step  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]
