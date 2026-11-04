from datetime import UTC, datetime
from decimal import Decimal

import pytest

from taos.domain.types import Fill, MarketRules, Position
from taos.oms.ids import client_order_id
from taos.oms.positions import apply_fill, closable_qty
from taos.oms.state_machine import (
    ACTIVE,
    TERMINAL,
    IllegalTransitionError,
    check_transition,
    path_to,
)

D = Decimal
T0 = datetime(2026, 11, 4, tzinfo=UTC)
RULES = MarketRules("BTC/USDT", "BTC", "USDT", D("0.01"), D("0.00001"), D("0.00001"), D(5))
INTENT = "a" * 32


def _fill(side: str, qty: str, price: str, fee: str, asset: str) -> Fill:
    return Fill("paper", "f1", "c1", "BTC/USDT", side, D(qty), D(price), D(fee), asset, T0)  # type: ignore[arg-type]


def test_client_order_id_is_deterministic_and_short() -> None:
    first = client_order_id("demo", INTENT, "entry")

    assert first == client_order_id("demo", INTENT, "entry")
    assert first != client_order_id("demo", INTENT, "protective_stop")
    assert first != client_order_id("other", INTENT, "entry")
    assert len(first) <= 36
    assert first.endswith("-e1")


@pytest.mark.parametrize(
    ("intent", "attempt"), [("XYZ", 1), ("g" * 32, 1), (INTENT, 0), (INTENT, 100)]
)
def test_client_order_id_validates(intent: str, attempt: int) -> None:
    with pytest.raises(ValueError, match="must"):
        client_order_id("demo", intent, "entry", attempt)


def test_state_machine() -> None:
    check_transition("PROPOSED", "APPROVED")
    with pytest.raises(IllegalTransitionError):
        check_transition("FILLED", "CANCELLED")
    assert path_to("SUBMITTING", "FILLED") == ("SUBMITTED", "FILLED")
    assert path_to("SUBMITTED", "FILLED") == ("FILLED",)
    assert path_to("PARTIALLY_FILLED", "PARTIALLY_FILLED") == ("PARTIALLY_FILLED",)
    with pytest.raises(IllegalTransitionError):
        path_to("FILLED", "SUBMITTED")
    assert "FILLED" in TERMINAL
    assert "SUBMITTING" in ACTIVE


def test_buy_with_fee_in_base_uses_cost_paid() -> None:
    update = apply_fill(None, _fill("buy", "1", "100", "0.001", "BTC"), RULES, venue="paper")

    assert update.net_qty == D("0.999")
    assert update.position.qty == D("0.999")
    assert update.position.avg_entry == D(100) / D("0.999")


def test_adding_averages_entry() -> None:
    first = apply_fill(None, _fill("buy", "1", "100", "0", "BTC"), RULES, venue="paper").position
    second = apply_fill(first, _fill("buy", "1", "110", "0", "BTC"), RULES, venue="paper").position

    assert second.qty == D(2)
    assert second.avg_entry == D(105)


def test_sell_realizes_pnl_minus_quote_fee() -> None:
    position = Position("paper", "BTC/USDT", D(1), D(100), stop_price=D(95), stop_mode="native")

    update = apply_fill(
        position, _fill("sell", "0.5", "110", "0.055", "USDT"), RULES, venue="paper"
    )

    assert update.realized_delta == D("4.945")
    assert update.position.qty == D("0.5")
    assert update.position.stop_mode == "native"


def test_full_close_resets_stop_and_leftover_becomes_dust() -> None:
    position = Position(
        "paper", "BTC/USDT", D("0.10001"), D(100), stop_price=D(95), stop_mode="native"
    )

    update = apply_fill(position, _fill("sell", "0.1", "100", "0", "USDT"), RULES, venue="paper")

    assert update.dust_qty == D("0.00001")
    assert update.position.qty == 0
    assert update.position.stop_price is None
    assert update.position.stop_mode is None


def test_closable_qty_is_floored_and_bounded_by_free_balance() -> None:
    position = Position("paper", "BTC/USDT", D("0.123456"), D(100))

    assert closable_qty(position, D(1), RULES) == D("0.12345")
    assert closable_qty(position, D("0.1"), RULES) == D("0.1")
