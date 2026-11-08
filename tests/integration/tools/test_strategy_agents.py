"""Sesi agent strategi: review_candidate (llm_filter) dan keputusan penuh (llm_full)."""

import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.config.schema import TaosConfig
from taos.core.session_store import SessionStore
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, ToolCall, Usage
from taos.oms.journal import SignalRecord
from taos.skills.library import SignalOutcome
from taos.skills.runner import Candidate
from taos.strategy_agent import StrategyAgents
from taos.tools.builtin.trading_context import TradingContext
from tests.integration.oms.stack import SYMBOL
from tests.integration.skills.test_runner import example
from tests.integration.tools.conftest import Harness

D = Decimal
CANDIDATE = Candidate("ema-trend-4h", SYMBOL, "sig-1", D("100.01"), D("97.5"), D("0.19"), "cross")


def say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


_IDS = iter(range(10_000))


def use(name: str, **args: Any) -> NormalizedResponse:
    call = ToolCall(f"c{next(_IDS)}", name, args)
    return NormalizedResponse("", (call,), "tool_calls", Usage(1, 1), "m")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SessionStore]:
    opened = SessionStore.open(tmp_path / "state.db")
    yield opened
    opened.close()


def _agents(
    harness: Harness, store: SessionStore, *responses: NormalizedResponse
) -> StrategyAgents:
    trading = TradingContext(oms=harness.stack.oms, market=harness.reader, venue="paper",
                             symbols=(SYMBOL,), clock=harness.stack.clock)  # fmt: skip
    return StrategyAgents("demo", TaosConfig(), store, ScriptedModelClient(responses), trading,
                          "ema-trend-4h (llm_filter, 4h, BTC/USDT)")  # fmt: skip


def test_review_records_decision(harness: Harness, store: SessionStore, tmp_path: Path) -> None:
    agents = _agents(
        harness, store,
        use("review_candidate", action="approve", reason="trend ok", factor="0.5",
            tighter_stop="98"),
        say("Approved at half size."),
    )  # fmt: skip

    review = agents.review(CANDIDATE)

    assert (review.action, review.factor, review.tighter_stop) == ("approve", D("0.5"), D(98))
    conn = sqlite3.connect(tmp_path / "state.db")
    try:
        row = conn.execute("SELECT status, model, system_prompt FROM sessions").fetchone()
    finally:
        conn.close()
    assert row[0] == "ended"
    assert "ema-trend-4h (llm_filter" in row[2]


def test_review_without_decision_rejects(harness: Harness, store: SessionStore) -> None:
    review = _agents(harness, store, say("Looks fine to me.")).review(CANDIDATE)

    assert review.action == "reject"
    assert "no decision" in review.reason


@pytest.mark.parametrize("factor", ["2", "1.5"])
def test_review_cannot_enlarge(harness: Harness, store: SessionStore, factor: str) -> None:
    agents = _agents(
        harness, store,
        use("review_candidate", action="approve", reason="bigger", factor=factor),
        say("done"),
    )  # fmt: skip

    assert agents.review(CANDIDATE).action == "reject"  # tool menolak; tidak ada keputusan


def test_second_review_call_is_refused(harness: Harness, store: SessionStore) -> None:
    agents = _agents(
        harness, store,
        use("review_candidate", action="reject", reason="first"),
        use("review_candidate", action="approve", reason="second"),
        say("done"),
    )  # fmt: skip

    review = agents.review(CANDIDATE)

    assert (review.action, review.reason) == ("reject", "first")


def test_llm_full_order_is_linked_to_signal(harness: Harness, store: SessionStore) -> None:
    strategy = example(decision_mode="llm_full")
    journal = harness.stack.journal
    strategy_id = journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
    signal_id = journal.record_signal(SignalRecord(strategy_id, SYMBOL, "paper", "long", "k"))
    assert signal_id is not None
    agents = _agents(
        harness, store,
        use("propose_order", symbol=SYMBOL, side="buy", type="market", qty="0.1",
            stop_loss="97", rationale="playbook says go"),
        say("Bought."),
    )  # fmt: skip

    detail = agents.decide(strategy, SYMBOL, SignalOutcome("long", "cross"), signal_id)

    assert detail.startswith("completed")
    row = harness.stack.conn.execute(
        "SELECT strategy_id, signal_id, origin FROM order_intents WHERE rationale = ?",
        ("playbook says go",),
    ).fetchone()
    assert row == (strategy_id, signal_id, "agent")


def test_llm_full_scope_one_entry_and_ownership(harness: Harness, store: SessionStore) -> None:
    strategy = example(decision_mode="llm_full")
    journal = harness.stack.journal
    strategy_id = journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
    signal_id = journal.record_signal(SignalRecord(strategy_id, SYMBOL, "paper", "long", "k2"))
    assert signal_id is not None
    order = {"symbol": SYMBOL, "side": "buy", "type": "market", "qty": "0.05", "stop_loss": "97"}
    agents = _agents(
        harness, store,
        use("propose_order", **order),
        use("propose_order", **order),  # entry kedua untuk sinyal yang sama
        say("done"),
    )  # fmt: skip

    agents.decide(strategy, SYMBOL, SignalOutcome("long", "cross"), signal_id)

    entries = harness.stack.conn.execute(
        "SELECT COUNT(*) FROM order_intents WHERE signal_id = ? AND side = 'buy'", (signal_id,)
    ).fetchone()[0]
    assert entries == 1


def test_llm_full_cannot_close_foreign_position(harness: Harness, store: SessionStore) -> None:
    harness.stack.buy("0.1")  # posisi operator
    strategy = example(decision_mode="llm_full")
    journal = harness.stack.journal
    strategy_id = journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
    signal_id = journal.record_signal(SignalRecord(strategy_id, SYMBOL, "paper", "flat", "k3"))
    assert signal_id is not None
    agents = _agents(harness, store, use("close_position", symbol=SYMBOL), say("closed"))

    agents.decide(strategy, SYMBOL, SignalOutcome("flat", "cross down"), signal_id)

    assert harness.stack.journal.position("paper", SYMBOL).qty > 0  # type: ignore[union-attr]


def _signal(harness: Harness) -> tuple[str, str]:
    journal = harness.stack.journal
    sid = journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
    signal = journal.record_signal(SignalRecord(sid, SYMBOL, "paper", "long", "k-cost", "cross"))
    assert signal is not None
    return sid, signal


def _costs(harness: Harness) -> list[tuple[object, ...]]:
    return harness.stack.conn.execute(
        "SELECT strategy_id, signal_id, input_tokens FROM llm_costs ORDER BY rowid"
    ).fetchall()


def test_review_costs_are_allocated_to_strategy_and_signal(
    harness: Harness, store: SessionStore
) -> None:
    sid, signal = _signal(harness)
    candidate = Candidate("ema-trend-4h", SYMBOL, signal, D("100.01"), D("97.5"), D("0.19"),
                          "cross", strategy_id=sid)  # fmt: skip
    agents = _agents(
        harness, store, use("review_candidate", action="reject", reason="no"), say("Rejected.")
    )

    agents.review(candidate)

    assert _costs(harness) == [(sid, signal, 1), (sid, signal, 1)]


def test_full_decision_costs_are_allocated(harness: Harness, store: SessionStore) -> None:
    _sid, signal = _signal(harness)
    agents = _agents(harness, store, say("No trade: spread too wide."))

    agents.decide(example(decision_mode="llm_full"), SYMBOL, SignalOutcome("long", "x"), signal)

    [(strategy_id, signal_id, _tokens)] = _costs(harness)
    assert strategy_id is not None
    assert signal_id == signal


def test_cost_with_unknown_owner_is_still_counted(harness: Harness, store: SessionStore) -> None:
    candidate = Candidate("ema-trend-4h", SYMBOL, "missing-signal", D("100.01"), D("97.5"),
                          D("0.19"), "cross", strategy_id="missing-strategy")  # fmt: skip
    agents = _agents(harness, store, say("No decision."))

    agents.review(candidate)

    assert _costs(harness) == [(None, None, 1)]
