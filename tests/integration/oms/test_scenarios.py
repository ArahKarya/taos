"""Skenario PRD S6 dan S8, dan invarian 8.4 nomor 8 (tidak ada posisi tanpa stop terlalu lama)."""

import sqlite3
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from taos.oms.reconcile import reconcile
from taos.oms.state_machine import ACTIVE
from taos.venues.base import VenueError
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


def _guardian_events(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT event FROM guardian_events ORDER BY rowid")]


def _position_qty(stack: Stack) -> Decimal:
    position = stack.journal.position("paper", SYMBOL)
    return position.qty if position else D(0)


# --- S8 ------------------------------------------------------------------------------------


def test_s8_native_stop_fails_three_times_then_guardian_and_market_close(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.venue.stop_failures = 3

        result = stack.buy("0.1", stop="97.00")

        assert result.status == "FILLED"
        assert _position_qty(stack) == 0  # ditutup market setelah 3 kegagalan
        assert _guardian_events(stack.conn) == ["registered"]
        expired = stack.conn.execute(
            "SELECT COUNT(*) FROM orders WHERE role = 'protective_stop' AND status = 'EXPIRED'"
        ).fetchone()[0]
        assert expired == 3  # tiap percobaan dipastikan tidak ada di venue, tidak dikirim ulang
        assert stack.killswitch.state().global_mode is None
    finally:
        stack.conn.close()


def test_s8_on_venue_without_native_stop_guardian_closes_at_stop(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, native_stop=False)
    try:
        result = stack.buy("0.05", stop="97.00")  # tanpa native stop: batas R8 1%
        assert result.accepted, result.reason
        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.stop_mode == "guardian"

        stack.set_price("98.00", "98.02")
        stack.tick()
        assert _position_qty(stack) > 0

        stack.set_price("96.95", "96.97")
        stack.tick()

        assert _position_qty(stack) == 0
        assert _guardian_events(stack.conn) == ["registered", "triggered", "executed"]
    finally:
        stack.conn.close()


def test_guardian_closes_even_when_agent_feed_is_frozen(tmp_path: Path) -> None:
    # Feed agent/risk macet; guardian punya feed sendiri dan origin guardian melewati R4/R7/R13.
    stack = make_stack(tmp_path, native_stop=False)
    try:
        stack.buy("0.05", stop="97.00")
        stack.book.frozen_at = stack.clock()
        stack.clock.advance(120)
        stack.book.bid, stack.book.ask = D("96.00"), D("96.02")
        stack.guardian_feed.set(
            stack.book.quote().__class__(
                "paper", SYMBOL, D("96.00"), D("96.02"), D("96.01"), stack.clock(), stack.clock()
            )
        )

        stack.guardian.tick()

        assert _position_qty(stack) == 0
    finally:
        stack.conn.close()


def test_stop_failure_and_failed_close_activates_kill_switch(tmp_path: Path) -> None:
    # Stop gagal dan venue tak bisa ditanya: status stop tidak pasti, penutupan darurat ditolak
    # (kapasitas pengurang habis oleh stop yang belum pasti). PRD 8.3 butir 6 -> kill switch.
    stack = make_stack(tmp_path)
    try:
        stack.venue.stop_failures = 3
        stack.venue.lookup_fails = True

        stack.buy("0.1", stop="97.00")

        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.stop_mode == "guardian"  # guardian tetap menjaga
        assert stack.killswitch.state().global_mode == "kill"
        trigger = stack.conn.execute(
            "SELECT trigger FROM kill_switch_events ORDER BY rowid DESC LIMIT 1"
        ).fetchone()[0]
        assert trigger == "stop_failure"
        assert "failed" in _guardian_events(stack.conn)
    finally:
        stack.conn.close()


# --- S6 ------------------------------------------------------------------------------------


def test_s6_order_never_reached_venue_is_expired_not_resent(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.venue.lookup_fails = True
        original = stack.venue.place

        def unreachable(order: object) -> object:
            raise VenueError("timeout", transient=True)

        stack.venue.place = unreachable  # type: ignore[method-assign]
        result = stack.buy("0.1")
        assert result.status == "SUBMITTING"

        # "Restart": venue bisa dihubungi lagi, rekonsiliasi memutuskan.
        stack.venue.place = original  # type: ignore[method-assign]
        stack.venue.lookup_fails = False
        assert reconcile(stack.oms) == "ok"

        order = stack.journal.order(result.order_id) if result.order_id else None
        assert order is not None
        assert order.status == "EXPIRED"
        assert stack.venue.open_orders() == ()
        assert _position_qty(stack) == 0
    finally:
        stack.conn.close()


def test_s6_order_that_reached_venue_is_adopted_and_protected(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.venue.crash_after_send = True
        stack.venue.lookup_fails = True

        result = stack.buy("0.1", stop="97.00")
        assert result.status == "SUBMITTING"
        fills_at_venue = len(stack.venue.fetch_fills(stack.clock() - timedelta(hours=1)))

        stack.venue.lookup_fails = False
        status = reconcile(stack.oms)

        assert status == "ok"
        order = stack.journal.order(result.order_id) if result.order_id else None
        assert order is not None
        assert order.status == "FILLED"
        assert len(stack.venue.fetch_fills(stack.clock() - timedelta(hours=1))) >= fills_at_venue
        # Order entry hanya ada satu kali di venue: tidak dikirim ulang.
        entries = stack.conn.execute(
            "SELECT COUNT(*) FROM paper_orders WHERE client_order_id = ?", (order.client_order_id,)
        ).fetchone()[0]
        assert entries == 1
        stack.oms.protect("paper", SYMBOL)
        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.stop_mode == "native"
    finally:
        stack.conn.close()


# --- invarian 8.4 nomor 8 ------------------------------------------------------------------

actions = st.lists(
    st.one_of(
        st.tuples(st.just("buy"), st.sampled_from(["0.05", "0.1", "0.15"])),
        st.tuples(st.just("fail_stops"), st.integers(1, 4).map(str)),
        st.tuples(st.just("price"), st.sampled_from(["99", "98", "97.5", "96.9", "101"])),
        st.tuples(st.just("wait"), st.sampled_from(["1", "5", "12"])),
        st.tuples(st.just("lookup_down"), st.sampled_from(["on", "off"])),
    ),
    max_size=25,
)


@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(actions, st.booleans())
def test_invariant_8_no_position_without_stop_beyond_timeout(
    tmp_path_factory: object, sequence: list[tuple[str, str]], native: bool
) -> None:
    import tempfile  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as directory:
        stack = make_stack(Path(directory), native_stop=native)
        try:
            for action, value in sequence:
                _apply(stack, action, value)
                stack.tick(0)
                _assert_protected(stack)
        finally:
            stack.conn.close()
    del tmp_path_factory


def _apply(stack: Stack, action: str, value: str) -> None:
    if action == "buy":
        stack.buy(value, stop="97.00" if stack.book.bid > D("97.6") else "95.00")
    elif action == "fail_stops":
        stack.venue.stop_failures = int(value)
    elif action == "price":
        bid = D(value)
        stack.set_price(str(bid), str(bid + D("0.02")))
    elif action == "wait":
        stack.tick(float(value))
    else:
        stack.venue.lookup_fails = value == "on"


def _assert_protected(stack: Stack) -> None:
    position = stack.journal.position("paper", SYMBOL)
    if position is None or position.qty <= 0:
        return
    if position.stop_mode == "guardian" and position.stop_price is not None:
        return
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    if stop is not None and stop.status in ACTIVE:
        return
    opened = stack.journal.position_opened_at("paper", SYMBOL)
    assert opened is not None
    assert stack.clock() - opened <= timedelta(seconds=10), "position unprotected beyond timeout"
