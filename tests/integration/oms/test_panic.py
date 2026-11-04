"""S3: /kill <= 5 detik dengan stop tetap aktif; /panic menutup semua walaupun feed macet."""

import time
from decimal import Decimal
from pathlib import Path

from taos.domain.types import OrderIntent
from taos.oms.oms import SubmitResult
from taos.oms.panic import KillSwitchMonitor, enforce
from taos.oms.state_machine import ACTIVE
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


def _resting_buy(stack: Stack) -> SubmitResult:
    intent = OrderIntent(
        venue="paper",
        symbol=SYMBOL,
        side="buy",
        type="limit",
        qty=D("0.1"),
        limit_price=D(95),
        attached_stop_loss=D(92),
        created_at=stack.clock(),
    )  # type: ignore[attr-defined]
    return stack.oms.submit(intent)


def test_kill_cancels_opening_orders_keeps_stops_within_5s(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    monitor = KillSwitchMonitor(stack.oms)
    try:
        stack.buy("0.1", stop="97.00")
        resting = _resting_buy(stack)
        stop_id = stack.journal.stop_order_id("paper", SYMBOL)
        monitor.start()

        started = time.monotonic()
        stack.killswitch.activate(mode="kill", trigger="operator", actor="operator:cli")
        while time.monotonic() - started < 5:
            order = stack.journal.order(resting.order_id) if resting.order_id else None
            if order is not None and order.status == "CANCELLED":
                break
            time.sleep(0.05)
        elapsed = time.monotonic() - started

        assert elapsed < 5
        stop = stack.journal.order(stop_id) if stop_id else None
        assert stop is not None
        assert stop.status in ACTIVE  # stop proteksi tetap aktif (B14)
        assert stack.buy("0.1").decision.failed_check == "R1"
        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.qty > 0  # kill tidak menutup posisi
    finally:
        monitor.stop()
        stack.conn.close()


def test_panic_closes_everything_with_frozen_feed(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1", stop="97.00")
        _resting_buy(stack)
        # Feed harga untuk agent/risk macet 10 menit; book venue (pasar sungguhan) tetap ada.
        stack.book.frozen_at = stack.clock()
        stack.clock.advance(600)

        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")
        result = enforce(stack.oms)

        assert result.mode == "panic"
        assert result.closed == 1
        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.qty == 0
        assert stack.journal.active_orders("paper") == []
        closes = stack.conn.execute(
            "SELECT i.origin FROM orders o JOIN order_intents i ON i.id = o.intent_id"
            " WHERE o.role = 'close'"
        ).fetchall()
        assert closes == [("operator",)]
    finally:
        stack.conn.close()


def test_enforce_is_idempotent_and_noop_when_off(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        assert enforce(stack.oms).mode is None
        stack.buy("0.1")
        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

        first = enforce(stack.oms)
        second = enforce(stack.oms)

        assert first.closed == 1
        assert (second.cancelled, second.closed) == (0, 0)
    finally:
        stack.conn.close()


def test_venue_scoped_kill_only_affects_that_venue(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.killswitch.activate(
            mode="kill", trigger="operator", actor="operator:cli", venue="other"
        )

        assert enforce(stack.oms).mode is None
        assert stack.buy("0.1").accepted
    finally:
        stack.conn.close()


def test_uncertain_orders_are_left_to_reconciliation(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.venue.crash_after_send = True
        stack.venue.lookup_fails = True
        uncertain = _resting_buy(stack)
        assert uncertain.status == "SUBMITTING"
        stack.killswitch.activate(mode="kill", trigger="operator", actor="operator:cli")

        result = enforce(stack.oms)

        assert result.cancelled == 0
        record = stack.journal.order(uncertain.order_id) if uncertain.order_id else None
        assert record is not None
        assert record.status == "SUBMITTING"
    finally:
        stack.conn.close()


def test_panic_reports_failed_close(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        stack.book.depth = D("0.00001")  # pasar tidak sanggup menyerap penutupan
        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

        result = enforce(stack.oms)

        assert result.closed == 0
    finally:
        stack.conn.close()


def test_monitor_survives_errors(tmp_path: Path, monkeypatch: object) -> None:
    import threading  # noqa: PLC0415

    import taos.oms.panic as panic_module  # noqa: PLC0415

    stack = make_stack(tmp_path)
    calls: list[int] = []
    again = threading.Event()

    def flaky(_oms: object) -> object:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        again.set()
        return None

    monkeypatch.setattr(panic_module, "enforce", flaky)  # type: ignore[attr-defined]
    monitor = KillSwitchMonitor(stack.oms, interval_s=0)
    monitor.start()
    monitor.start()
    try:
        assert again.wait(3)
    finally:
        monitor.stop()
        stack.conn.close()
