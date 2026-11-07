from decimal import Decimal
from pathlib import Path

import pytest

from taos.oms.state_machine import ACTIVE
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> object:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _stop(stack: Stack) -> object:
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    return stack.journal.order(stop_id) if stop_id else None


def test_tighten_moves_native_stop(stack: Stack) -> None:
    stack.buy("0.1", stop="97.00")

    result = stack.oms.move_stop("paper", SYMBOL, D("98.005"))

    assert result.ok, result.reason
    assert result.new_stop == D("98.01")  # dibulatkan ke arah aman (stop jual: ke atas)
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.stop_price == D("98.01")
    stop = _stop(stack)
    assert stop is not None
    assert stop.status in ACTIVE  # type: ignore[attr-defined]
    assert stop.trigger_price == D("98.01")  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("new", "fragment"),
    [("96.00", "loosen"), ("97.00", "loosen"), ("99.99", "spread"), ("150", "spread")],
)
def test_rejects_loosening_or_crossing_market(stack: Stack, new: str, fragment: str) -> None:
    stack.buy("0.1", stop="97.00")

    result = stack.oms.move_stop("paper", SYMBOL, D(new))

    assert not result.ok
    assert fragment in result.reason
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.stop_price == D(97)


def test_no_position(stack: Stack) -> None:
    result = stack.oms.move_stop("paper", SYMBOL, D(98))

    assert not result.ok
    assert "no open position" in result.reason


def test_guardian_mode_updates_price_only(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, native_stop=False)
    try:
        stack.buy("0.05", stop="97.00")

        result = stack.oms.move_stop("paper", SYMBOL, D(98))

        assert result.ok
        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert (position.stop_price, position.stop_mode) == (D(98), "guardian")
    finally:
        stack.conn.close()
