"""Regresi dari review silang OMS (B15)."""

import threading
from decimal import Decimal
from pathlib import Path

from taos.domain.types import Fill, Position
from taos.oms.positions import apply_fill
from taos.oms.reconcile import reconcile
from taos.oms.state_machine import ACTIVE
from tests.integration.oms.stack import RULES, SYMBOL, T0, Stack, make_stack

D = Decimal


def _qty(stack: Stack) -> Decimal:
    position = stack.journal.position("paper", SYMBOL)
    return position.qty if position else D(0)


def _stop(stack: Stack) -> object:
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    return stack.journal.order(stop_id) if stop_id else None


def _reduce(stack: Stack, qty: str) -> None:
    result = stack.oms.reduce_position("paper", SYMBOL, D(qty), origin="operator", reason="test")
    assert result is not None
    assert result.accepted, result.reason


# H1 + H2 ----------------------------------------------------------------------------------


def test_guardian_thread_and_reconcile_do_not_race(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    errors: list[BaseException] = []
    stop = threading.Event()

    def guardian_loop() -> None:
        while not stop.is_set():
            try:
                stack.guardian.tick()
            except BaseException as exc:
                errors.append(exc)

    try:
        stack.buy("0.1")
        thread = threading.Thread(target=guardian_loop)
        thread.start()
        for _ in range(200):
            reconcile(stack.oms)
            stack.oms.record_pnl()
            stack.oms.snapshot()
        stop.set()
        thread.join()
    finally:
        stack.conn.close()

    assert errors == []


def test_guardian_loop_survives_errors_outside_checks(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    calls: list[int] = []
    ticked = threading.Event()

    def flaky() -> list[Position]:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("db hiccup")
        ticked.set()
        return []

    stack.journal.positions = flaky  # type: ignore[method-assign]
    stack.guardian._interval = 0
    stack.guardian.start()
    try:
        assert ticked.wait(3), "guardian thread died after the first error"
    finally:
        stack.guardian.stop()
        stack.conn.close()


# H3 ---------------------------------------------------------------------------------------


def test_shrunk_position_after_lost_stop_is_reprotected(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        stop = _stop(stack)
        stack.venue.cancel(stop.client_order_id)  # type: ignore[attr-defined]
        stack.oms.sync()
        _reduce(stack, "0.04")

        stack.tick(1)

        active = _stop(stack)
        assert active is not None
        assert active.status in ACTIVE  # type: ignore[attr-defined]
        assert active.qty == _qty(stack) == D("0.0599")  # type: ignore[attr-defined]
    finally:
        stack.conn.close()


def test_partial_reduce_resizes_oversized_stop(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        _reduce(stack, "0.04")

        active = _stop(stack)
        assert active is not None
        assert active.qty == _qty(stack)  # type: ignore[attr-defined]
    finally:
        stack.conn.close()


def test_unprotected_position_is_closed_after_timeout_even_without_entry_basis(
    tmp_path: Path,
) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        stack.venue.stop_failures = 999  # stop tidak pernah bisa dipasang ulang
        stack.venue.lookup_fails = False
        stop = _stop(stack)
        stack.venue.cancel(stop.client_order_id)  # type: ignore[attr-defined]
        stack.oms.reduce_position("paper", SYMBOL, D("0.04"), origin="operator", reason="test")

        for _ in range(3):
            stack.tick(6)

        assert _qty(stack) == 0
    finally:
        stack.conn.close()


# H4 ---------------------------------------------------------------------------------------


def test_reconcile_without_price_is_mismatch_not_dust(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.venue.seed_balance("BTC", D(5))
        stack.market.quotes.clear()

        assert reconcile(stack.oms) == "mismatch"
        assert not stack.journal.reconciliation_ok("paper")
    finally:
        stack.conn.close()


def test_recorded_dust_matches_venue(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        stack.oms.close_position("paper", SYMBOL, origin="operator", reason="x")

        assert reconcile(stack.oms) in {"ok", "dust_only"}
    finally:
        stack.conn.close()


# M5 ---------------------------------------------------------------------------------------


def test_guardian_closes_when_its_own_feed_is_stale(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, native_stop=False)
    try:
        stack.buy("0.05")
        for _ in range(3):  # feed guardian tidak diperbarui selama 15 detik
            stack.clock.advance(5)
            stack.refresh(refresh_guardian=False)
            stack.oms.sync()
            stack.guardian.tick()

        assert _qty(stack) == 0
    finally:
        stack.conn.close()


# M6 ---------------------------------------------------------------------------------------


def _fill(side: str, qty: str, price: str, fee: str, asset: str) -> Fill:
    return Fill("paper", "f", "c", SYMBOL, side, D(qty), D(price), D(fee), asset, T0)  # type: ignore[arg-type]


def test_buy_quote_fee_is_part_of_cost() -> None:
    update = apply_fill(None, _fill("buy", "1", "100", "0.1", "USDT"), RULES, venue="paper")

    assert update.position.qty == D(1)
    assert update.position.avg_entry == D("100.1")


def test_third_asset_fee_is_not_valued_as_base() -> None:
    position = Position("paper", SYMBOL, D(1), D(100))

    update = apply_fill(position, _fill("sell", "1", "110", "0.01", "BNB"), RULES, venue="paper")

    assert update.realized_delta == D(10)  # fee BNB tidak dinilai sebagai BTC


def test_oversell_does_not_go_negative() -> None:
    position = Position("paper", SYMBOL, D("0.5"), D(100))

    update = apply_fill(position, _fill("sell", "0.7", "100", "0", "USDT"), RULES, venue="paper")

    assert update.position.qty == 0


# S6 dengan restart sungguhan ----------------------------------------------------------------


def test_s6_real_restart_adopts_and_protects(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    stack.venue.crash_after_send = True
    stack.venue.lookup_fails = True
    stack.venue.stop_failures = 0
    result = stack.buy("0.1", stop="97.00")
    assert result.status == "SUBMITTING"
    # Proses "mati": objek OMS dibuang tanpa sync atau proteksi.
    restarted = make_stack(tmp_path, reuse=stack)
    try:
        assert reconcile(restarted.oms) == "ok"

        position = restarted.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.qty == D("0.0999")
        stop = _stop(restarted)
        assert stop is not None
        assert stop.status in ACTIVE  # type: ignore[attr-defined]
        count = restarted.conn.execute(
            "SELECT COUNT(*) FROM paper_orders WHERE client_order_id = ?",
            (result.client_order_id,),
        ).fetchone()[0]
        assert count == 1
    finally:
        restarted.conn.close()


# Cakupan jalur baru -------------------------------------------------------------------------


def test_reduce_position_without_position_is_noop(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        assert (
            stack.oms.reduce_position("paper", SYMBOL, D(1), origin="operator", reason="x") is None
        )
    finally:
        stack.conn.close()


def test_reduce_below_lot_keeps_position_protected(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")

        assert (
            stack.oms.reduce_position("paper", SYMBOL, D("0.000001"), origin="operator", reason="x")
            is None
        )
        active = _stop(stack)
        assert active is not None
        assert active.status in ACTIVE  # type: ignore[attr-defined]
    finally:
        stack.conn.close()


def test_resolve_uncertain_adopts_or_expires(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.venue.crash_after_send = True
        stack.venue.lookup_fails = True
        result = stack.buy("0.1")
        assert result.status == "SUBMITTING"

        stack.oms.resolve_uncertain("paper")  # venue masih tak bisa ditanya: dibiarkan
        record = stack.journal.order(result.order_id)
        assert record is not None
        assert record.status == "SUBMITTING"

        stack.venue.lookup_fails = False
        stack.oms.resolve_uncertain("paper", SYMBOL)
        record = stack.journal.order(result.order_id)
        assert record is not None
        assert record.status == "SUBMITTED"
    finally:
        stack.conn.close()


def test_unverified_native_stop_leads_to_close(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        stack.venue.lookup_fails = True  # status stop tak bisa lagi dikonfirmasi

        for _ in range(12):
            stack.tick(1)

        assert _qty(stack) == 0
    finally:
        stack.conn.close()
