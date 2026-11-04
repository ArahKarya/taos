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
from taos.venues.paper import PaperVenue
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


def test_uncertain_stops_do_not_block_the_emergency_close(tmp_path: Path) -> None:
    # Stop gagal dan venue tak bisa ditanya: status stop tidak pasti. Penutupan darurat tetap
    # jalan: pengurang yang belum pasti tidak memakan kapasitas (spot: venue menolak oversell).
    stack = make_stack(tmp_path)
    try:
        stack.venue.stop_failures = 3
        stack.venue.lookup_fails = True

        stack.buy("0.1", stop="97.00")

        assert _position_qty(stack) == 0
    finally:
        stack.conn.close()


def test_failed_emergency_close_activates_kill_switch(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1", stop="97.00")
        stack.venue.stop_failures = 999
        stack.book.depth = D("0.00001")  # pasar tidak sanggup menyerap penutupan
        stop_id = stack.journal.stop_order_id("paper", SYMBOL)
        stop = stack.journal.order(stop_id) if stop_id else None
        assert stop is not None
        stack.venue.cancel(stop.client_order_id)  # stop hilang -> proteksi ulang gagal

        stack.oms.sync()

        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.qty > 0
        assert position.stop_mode == "guardian"  # guardian tetap menjaga
        assert stack.killswitch.state().global_mode == "kill"
        trigger = stack.conn.execute(
            "SELECT trigger FROM kill_switch_events ORDER BY rowid DESC LIMIT 1"
        ).fetchone()[0]
        assert trigger == "stop_failure"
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

TIMEOUT = timedelta(seconds=10)
actions = st.lists(
    st.one_of(
        st.tuples(st.just("buy"), st.sampled_from(["0.05", "0.1", "0.15"])),
        st.tuples(st.just("fail_stops"), st.sampled_from(["1", "3", "999", "0"])),
        st.tuples(st.just("price"), st.sampled_from(["99", "98", "97.5", "96.9", "101"])),
        st.tuples(st.just("wait"), st.sampled_from(["1", "5", "12"])),
        st.tuples(st.just("lookup_down"), st.sampled_from(["on", "off"])),
        st.tuples(st.just("cancel_stop_at_venue"), st.just("")),
        st.tuples(st.just("reduce"), st.sampled_from(["0.02", "0.04"])),
        st.tuples(st.just("guardian_feed"), st.sampled_from(["freeze", "live"])),
        # Bobot ekstra untuk keadaan berbahaya: stop hilang, stop gagal, lalu waktu lama berlalu.
        st.tuples(st.just("cancel_stop_at_venue"), st.just("")),
        st.tuples(st.just("fail_stops"), st.just("999")),
        st.tuples(st.just("wait"), st.just("12")),
        st.tuples(st.just("wait"), st.just("12")),
    ),
    max_size=30,
    # Selalu mulai dengan posisi terbuka: tanpa posisi, invarian ini tidak teruji sama sekali.
).map(lambda rest: [("buy", "0.1"), *rest])


@settings(
    max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(actions, st.booleans())
def test_invariant_8_no_position_without_stop_beyond_timeout(
    tmp_path_factory: object, sequence: list[tuple[str, str]], native: bool
) -> None:
    import tempfile  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as directory:
        stack = make_stack(Path(directory), native_stop=native)
        state = {"frozen": False, "last_protected": stack.clock()}
        try:
            for action, value in sequence:
                _apply(stack, action, value, state)
                _second(stack, state)
        finally:
            stack.conn.close()
    del tmp_path_factory


def _second(stack: Stack, state: dict[str, object]) -> None:
    """Satu detik berlalu (guardian di runtime memeriksa tiap detik), lalu periksa invarian."""
    stack.clock.advance(1)
    stack.book.frozen_at = None
    stack.refresh(refresh_guardian=not state["frozen"])
    stack.venue.process_market()
    stack.oms.sync()
    stack.guardian.tick()
    if _protected(stack):
        state["last_protected"] = stack.clock()
    unprotected_for = stack.clock() - state["last_protected"]  # type: ignore[operator]
    # Batas: timeout + satu siklus pemeriksaan guardian.
    assert unprotected_for <= TIMEOUT + timedelta(seconds=1), "position unprotected too long"


def _apply(stack: Stack, action: str, value: str, state: dict[str, object]) -> None:
    if action == "buy":
        stack.buy(value, stop="97.00" if stack.book.bid > D("97.6") else "95.00")
    elif action == "fail_stops":
        stack.venue.stop_failures = int(value)
    elif action == "price":
        bid = D(value)
        stack.book.bid, stack.book.ask = bid, bid + D("0.02")
    elif action == "wait":
        for _ in range(int(value) - 1):
            _second(stack, state)
    elif action == "lookup_down":
        stack.venue.lookup_fails = value == "on"
    elif action == "cancel_stop_at_venue":
        stop_id = stack.journal.stop_order_id("paper", SYMBOL)
        stop = stack.journal.order(stop_id) if stop_id else None
        if stop is not None:
            stack.venue.cancel(stop.client_order_id)
    elif action == "reduce":
        stack.oms.reduce_position("paper", SYMBOL, D(value), origin="operator", reason="test")
    else:
        state["frozen"] = value == "freeze"


def _protected(stack: Stack) -> bool:
    """Bukti posisi terlindungi: tidak ada posisi, stop native aktif seukuran posisi di VENUE,
    atau mode guardian dengan feed guardian yang segar."""
    position = stack.journal.position("paper", SYMBOL)
    if position is None or position.qty <= 0:
        return True
    if position.stop_mode == "guardian":
        return position.stop_price is not None and not stack.guardian_feed.is_stale(SYMBOL, TIMEOUT)
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    if stop is None:
        return False
    # Baca state venue paper langsung (lapisan "flaky" hanya mensimulasikan API yang gagal).
    at_venue = PaperVenue.get_order(stack.venue, stop.client_order_id)
    if at_venue is None or at_venue.status not in ACTIVE:
        return False
    return at_venue.qty - at_venue.filled_qty >= position.qty - D("0.00001")
