import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.domain.types import OrderIntent
from taos.oms.reconcile import reconcile
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _events(conn: sqlite3.Connection, order_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT to_status FROM order_events WHERE order_id = ? ORDER BY rowid", (order_id,)
    ).fetchall()
    return [r[0] for r in rows]


def _decision_count(conn: sqlite3.Connection, decision: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM risk_decisions WHERE decision = ?", (decision,)
    ).fetchone()[0]


# --- jalur normal --------------------------------------------------------------------------


def test_entry_fills_and_gets_a_native_stop(stack: Stack) -> None:
    result = stack.buy("0.1", stop="97.00")

    assert result.accepted, result.reason
    assert result.status == "FILLED"
    assert _events(stack.conn, result.order_id) == [
        "PROPOSED",
        "APPROVED",
        "SUBMITTING",
        "SUBMITTED",
        "FILLED",
    ]
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == D("0.0999")  # fee 10 bps dipotong dari BTC (FR-OMS-04)
    assert position.stop_price == D(97)
    assert position.stop_mode == "native"
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    assert stop is not None
    assert (stop.role, stop.status, stop.origin, stop.qty) == (
        "protective_stop",
        "SUBMITTED",
        "guardian",
        D("0.0999"),
    )


def test_order_net_qty_and_avg_price(stack: Stack) -> None:
    result = stack.buy("0.1")

    order = stack.journal.order(result.order_id)
    assert order is not None
    assert (order.filled_qty, order.net_qty, order.avg_price) == (
        D("0.1"),
        D("0.0999"),
        D("100.01"),
    )


def test_rejected_intent_is_journaled_without_order(stack: Stack) -> None:
    result = stack.buy("0.1", stop="")

    assert not result.accepted
    assert result.order_id is None
    assert result.decision.failed_check == "R18"
    assert _decision_count(stack.conn, "rejected") == 1
    assert stack.conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def test_in_flight_orders_count_toward_exposure(stack: Stack) -> None:
    # Limit beli jauh di bawah pasar tetap dihitung exposure-nya sampai dibatalkan (PRD 8.1).
    for _ in range(4):
        intent = OrderIntent(
            venue="paper",
            symbol=SYMBOL,
            side="buy",
            type="limit",
            qty=D("0.19"),
            limit_price=D(99),
            attached_stop_loss=D(96),
            created_at=stack.clock(),
        )
        stack.oms.submit(intent)
    decisions = [
        r[0] for r in stack.conn.execute("SELECT decision FROM risk_decisions ORDER BY rowid")
    ]

    # 0.19 x 99 = 18.81 per order; batas aset 10% = 100 -> order kelima ditolak
    assert decisions == ["approved"] * 4
    fifth = stack.oms.submit(
        OrderIntent(
            venue="paper",
            symbol=SYMBOL,
            side="buy",
            type="limit",
            qty=D("0.19"),
            limit_price=D(99),
            attached_stop_loss=D(96),
            created_at=stack.clock(),
        )
    )
    sixth = stack.oms.submit(
        OrderIntent(
            venue="paper",
            symbol=SYMBOL,
            side="buy",
            type="limit",
            qty=D("0.19"),
            limit_price=D(99),
            attached_stop_loss=D(96),
            created_at=stack.clock(),
        )
    )
    assert fifth.accepted
    assert sixth.decision.failed_check == "R9"


def test_native_stop_closes_position_when_hit(stack: Stack) -> None:
    stack.buy("0.1", stop="97.00")

    stack.set_price("96.90", "96.92")
    stack.tick()

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert position.realized_pnl < 0


def test_close_position_cancels_the_stop_first(stack: Stack) -> None:
    stack.buy("0.1")
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)

    result = stack.oms.close_position("paper", SYMBOL, origin="operator", reason="manual")

    assert result is not None
    assert result.accepted, result.reason
    stop = stack.journal.order(stop_id) if stop_id else None
    assert stop is not None
    assert stop.status == "CANCELLED"
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0


def test_adding_to_a_position_resizes_the_stop(stack: Stack) -> None:
    stack.buy("0.05", stop="97.00")
    first_stop = stack.journal.stop_order_id("paper", SYMBOL)
    stack.clock.advance(1)
    stack.buy("0.05", stop="97.50")

    position = stack.journal.position("paper", SYMBOL)
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    old = stack.journal.order(first_stop) if first_stop else None
    assert position is not None
    assert stop is not None
    assert old is not None
    assert old.status == "CANCELLED"
    assert stop.qty == position.qty == D("0.0999")
    assert position.stop_price == D("97.5")  # stop yang lebih ketat dipakai


# --- kill switch dan pemutus sirkuit -------------------------------------------------------


def test_daily_loss_activates_kill_switch(stack: Stack) -> None:
    # Satu trade tidak bisa merugi 3% (R8/R19 membatasinya); ekuitas awal hari dibuat lebih tinggi.
    stack.journal.record_pnl("demo", D(1040), D(0))

    result = stack.buy("0.1")

    assert result.decision.failed_check == "R15"
    assert result.decision.kill_triggers == ("R15",)
    assert stack.killswitch.state().global_mode == "kill"
    assert stack.buy("0.1").decision.failed_check == "R1"


def test_repeated_policy_rejections_trip_the_breaker(stack: Stack) -> None:
    for _ in range(10):
        stack.oms.submit(
            OrderIntent(
                venue="paper",
                symbol="DOGE/USDT",
                side="buy",
                type="market",
                qty=D(1),
                attached_stop_loss=D(1),
                created_at=stack.clock(),
            )
        )

    state = stack.killswitch.state()
    assert state.global_mode == "kill"


def test_transient_rejection_starts_cooldown(stack: Stack) -> None:
    stack.book.frozen_at = stack.clock()
    stack.clock.advance(30)
    stack.refresh()

    stale = stack.buy("0.1")
    stack.book.frozen_at = None
    stack.refresh()
    during = stack.buy("0.1")
    stack.clock.advance(61)
    stack.refresh()
    after = stack.buy("0.1")

    assert stale.decision.failed_check == "R4"
    assert during.decision.failed_check == "COOLDOWN"
    assert after.accepted, after.reason


# --- rekonsiliasi --------------------------------------------------------------------------


def test_reconciliation_mismatch_blocks_opening_orders(stack: Stack) -> None:
    stack.venue.seed_balance("BTC", D("0.5"))  # saldo yang tidak dikenal OMS

    assert reconcile(stack.oms) == "mismatch"
    assert stack.buy("0.1").decision.failed_check == "R5"


def test_fresh_profile_needs_reconciliation_before_trading(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.conn.execute("DELETE FROM reconciliations")

        assert stack.buy("0.1").decision.failed_check == "R5"
    finally:
        stack.conn.close()
