"""Regresi dari review silang kill/panic (B15)."""

from decimal import Decimal
from pathlib import Path

from taos.domain.types import OrderBook
from taos.marketdata.source import MarketDataError
from taos.oms.panic import enforce
from taos.oms.state_machine import ACTIVE
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


def _stop_active(stack: Stack) -> bool:
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    return stop is not None and stop.status in ACTIVE


def _qty(stack: Stack) -> Decimal:
    position = stack.journal.position("paper", SYMBOL)
    return position.qty if position else D(0)


def test_panic_with_market_data_outage_keeps_the_stop(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")

        def down(symbol: str, depth: int = 20) -> OrderBook:
            raise MarketDataError("exchange data down", transient=True)

        stack.book.order_book = down  # type: ignore[method-assign]
        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

        result = enforce(stack.oms)  # tidak boleh melempar

        assert result.closed == 0
        assert _qty(stack) > 0
        assert _stop_active(stack), "panic must not leave the position without its stop"
    finally:
        stack.conn.close()


def test_market_data_error_at_venue_is_a_venue_error(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:

        def down(symbol: str, depth: int = 20) -> OrderBook:
            raise MarketDataError("exchange data down", transient=True)

        stack.book.order_book = down  # type: ignore[method-assign]

        result = stack.buy("0.1")  # tidak boleh melempar ke pemanggil

        assert not result.accepted
    finally:
        stack.conn.close()


def test_kill_does_not_downgrade_panic(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")
        stack.killswitch.activate(mode="kill", trigger="R15", actor="system")

        assert stack.killswitch.state().global_mode == "panic"
    finally:
        stack.conn.close()


def test_panic_resolves_uncertain_orders_first(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.venue.crash_after_send = True
        stack.venue.lookup_fails = True
        uncertain = stack.buy("0.1")  # sampai di venue dan terisi, status lokal SUBMITTING
        assert uncertain.status == "SUBMITTING"
        stack.venue.lookup_fails = False
        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

        enforce(stack.oms)

        record = stack.journal.order(uncertain.order_id) if uncertain.order_id else None
        assert record is not None
        assert record.status not in {"SUBMITTING"}
        assert _qty(stack) == 0  # posisi dari order yang ternyata terisi ikut ditutup
    finally:
        stack.conn.close()


def test_protect_does_not_wipe_stop_verification(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        stop_id = stack.journal.stop_order_id("paper", SYMBOL)
        stop = stack.journal.order(stop_id) if stop_id else None
        assert stop is not None
        assert stack.oms.verified_at(stop.client_order_id) is not None

        stack.oms.protect("paper", SYMBOL)

        current_id = stack.journal.stop_order_id("paper", SYMBOL)
        current = stack.journal.order(current_id) if current_id else None
        assert current is not None
        assert stack.oms.verified_at(current.client_order_id) is not None
    finally:
        stack.conn.close()
