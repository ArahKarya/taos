"""B40 (F6L-3): di venue yang membatalkan order saat putus (dead-man), order pembuka baru hanya
dikirim setelah setiap posisi terbuka terbukti punya stop proteksi hidup di venue."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.domain.types import VenueAck
from taos.venues.base import OrderRequest, VenueCapabilities
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

DEAD_MAN = VenueCapabilities(native_stop=True, cancel_on_disconnect=True)


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    built.venue.capabilities = lambda: DEAD_MAN  # type: ignore[method-assign]
    placed: list[OrderRequest] = []
    original = built.venue.place

    def place(order: OrderRequest) -> VenueAck:
        placed.append(order)
        return original(order)

    built.venue.place = place  # type: ignore[method-assign]
    built.extra["placed"] = placed
    yield built
    built.conn.close()


def _stop_cid(stack: Stack) -> str:
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    assert stop_id is not None
    record = stack.journal.order(stop_id)
    assert record is not None
    return record.client_order_id


def _venue_cancels_everything(stack: Stack) -> None:
    """Dead-man terpicu: venue membatalkan semua order terbuka tanpa sepengetahuan OMS."""
    for order in stack.venue.open_orders():
        assert stack.venue.cancel(order.client_order_id).accepted


def test_lost_stop_is_replaced_before_the_next_opening_order(stack: Stack) -> None:
    assert stack.buy().accepted
    old_stop = _stop_cid(stack)
    _venue_cancels_everything(stack)
    placed: list[OrderRequest] = stack.extra["placed"]
    placed.clear()

    second = stack.buy(qty="0.05")

    assert second.accepted, second.reason
    kinds = [(o.type, o.reduce_only) for o in placed]
    assert kinds[0] == ("stop_market", True)  # stop pengganti lebih dulu
    assert ("market", False) in kinds[1:]
    replaced = placed[0]
    assert replaced.client_order_id != old_stop
    assert replaced.trigger_price is not None
    assert replaced.trigger_price == stack.journal.position("paper", SYMBOL).stop_price  # type: ignore[union-attr]


def test_opening_is_refused_while_the_stop_cannot_be_verified(stack: Stack) -> None:
    assert stack.buy().accepted
    placed: list[OrderRequest] = stack.extra["placed"]
    placed.clear()
    stack.venue.lookup_fails = True  # venue tak bisa ditanya: status stop tidak terbukti

    refused = stack.buy(qty="0.05")

    assert not refused.decision.approved
    assert "protective stop" in refused.reason
    assert [o for o in placed if not o.reduce_only] == []


def test_opening_with_a_live_stop_goes_through(stack: Stack) -> None:
    assert stack.buy().accepted
    stop = _stop_cid(stack)

    assert stack.buy(qty="0.05").accepted
    assert stack.venue.get_order(stop) is not None


def test_closing_orders_are_never_held_back(stack: Stack) -> None:
    assert stack.buy().accepted
    stack.venue.lookup_fails = True

    result = stack.oms.close_position("paper", SYMBOL, origin="operator", reason="test")

    assert result is not None
    assert result.decision.approved


def test_flat_positions_do_not_hold_back_a_new_opening(stack: Stack) -> None:
    assert stack.buy().accepted
    closed = stack.oms.close_position("paper", SYMBOL, origin="operator", reason="test")
    assert closed is not None
    assert closed.accepted

    assert stack.buy(qty="0.05").accepted


def test_guardian_protected_positions_pass_the_gate(tmp_path: Path) -> None:
    built = make_stack(tmp_path, native_stop=False)
    caps = VenueCapabilities(native_stop=False, cancel_on_disconnect=True)
    built.venue.capabilities = lambda: caps  # type: ignore[method-assign]
    try:
        assert built.buy(qty="0.06").accepted
        position = built.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.stop_mode == "guardian"

        assert built.buy(qty="0.06").accepted
    finally:
        built.conn.close()


# --- review B15 #124 -----------------------------------------------------------------------


def test_a_gap_rejection_does_not_cool_down_closing_the_unprotected_position(
    stack: Stack,
) -> None:
    assert stack.buy().accepted
    stack.venue.lookup_fails = True
    refused = stack.buy(qty="0.05")
    assert "protective stop" in refused.reason

    closed = stack.oms.close_position("paper", SYMBOL, origin="agent", reason="lost stop")

    assert closed is not None
    assert closed.decision.approved, closed.reason
    assert closed.decision.failed_check is None


def test_cheap_rejections_come_before_the_venue_sync(stack: Stack) -> None:
    assert stack.buy().accepted
    stack.killswitch.activate(mode="kill", trigger="operator", actor="operator:cli")
    synced: list[int] = []
    original = stack.oms.sync

    def counting_sync() -> None:
        synced.append(1)
        original()

    stack.oms.sync = counting_sync  # type: ignore[method-assign]

    refused = stack.buy(qty="0.05")

    assert refused.decision.failed_check == "R1"
    assert synced == []


def test_unexpected_sync_errors_refuse_the_opening_instead_of_raising(stack: Stack) -> None:
    assert stack.buy().accepted

    def broken(since: object) -> tuple[()]:
        raise RuntimeError("journal unreadable")

    stack.venue.fetch_fills = broken  # type: ignore[method-assign, assignment]

    refused = stack.buy(qty="0.05")

    assert not refused.decision.approved
    assert "protection check failed" in refused.reason
