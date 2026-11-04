from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from taos.domain.rounding import ceil_to_step, floor_to_step, round_price, validate_order
from taos.domain.types import MarketRules, OrderIntent

D = Decimal
RULES = MarketRules(
    "BTC/USDT", "BTC", "USDT", tick_size=D("0.01"), lot_size=D("0.00001"),
    min_qty=D("0.00001"), min_notional=D(5),
)  # fmt: skip

steps = st.sampled_from([D("0.00000001"), D("0.001"), D("0.01"), D("0.5"), D(1), D(10)])
values = st.decimals(min_value=D(0), max_value=D(10**9), allow_nan=False, allow_infinity=False,
                     places=10)  # fmt: skip


@given(values, steps)
def test_floor_is_a_multiple_not_above_input(value: Decimal, step: Decimal) -> None:
    result = floor_to_step(value, step)

    assert result % step == 0
    assert result <= value
    assert value - result < step


@given(values, steps)
def test_ceil_is_a_multiple_not_below_input(value: Decimal, step: Decimal) -> None:
    result = ceil_to_step(value, step)

    assert result % step == 0
    assert result >= value
    assert result - value < step


def test_tiny_tick() -> None:
    assert floor_to_step(D("0.123456789"), D("0.00000001")) == D("0.12345678")
    assert ceil_to_step(D("0.123456781"), D("0.00000001")) == D("0.12345679")


@pytest.mark.parametrize(("value", "step"), [(D(-1), D(1)), (D(1), D(0)), (D(1), D(-1))])
def test_invalid_inputs(value: Decimal, step: Decimal) -> None:
    with pytest.raises(ValueError, match="must be"):
        floor_to_step(value, step)


def test_rounding_rejects_float() -> None:
    with pytest.raises(TypeError):
        floor_to_step(0.5, D(1))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("side", "expected"),
    [
        ("buy", D("100.12")),  # limit beli: jangan bayar lebih; stop beli (short): picu lebih awal
        ("sell", D("100.13")),  # limit jual: jangan terima kurang; stop jual (long): picu awal
    ],
)
def test_round_price_is_safe_side(side: str, expected: Decimal) -> None:
    assert round_price(D("100.125"), D("0.01"), side=side) == expected  # type: ignore[arg-type]


def _intent(**overrides: object) -> OrderIntent:
    values: dict[str, object] = {
        "venue": "paper", "symbol": "BTC/USDT", "side": "buy", "type": "limit",
        "qty": D("0.001"), "limit_price": D("65000.00"),
    }  # fmt: skip
    values.update(overrides)
    return OrderIntent(**values)  # type: ignore[arg-type]


def test_valid_order_has_no_problems() -> None:
    assert validate_order(_intent(), RULES, reference_price=D(65000)) == ()


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"qty": D("0.000015")}, "lot"),
        ({"qty": D("0.000001")}, "min_qty"),
        ({"qty": D("0.00005"), "limit_price": D(65000)}, "min_notional"),
        ({"limit_price": D("65000.005")}, "tick"),
        ({"symbol": "ETH/USDT"}, "symbol"),
        ({"type": "market", "limit_price": None, "attached_stop_loss": D("64000.001")}, "tick"),
    ],
)
def test_invalid_orders(overrides: dict[str, object], fragment: str) -> None:
    problems = validate_order(_intent(**overrides), RULES, reference_price=D(65000))

    assert any(fragment in problem for problem in problems), problems


def test_market_order_notional_uses_reference_price() -> None:
    above = _intent(type="market", limit_price=None, qty=D("0.0001"))  # 6.5 USDT
    below = _intent(type="market", limit_price=None, qty=D("0.00007"))  # 4.55 USDT

    assert validate_order(above, RULES, reference_price=D(65000)) == ()
    assert any("min_notional" in p for p in validate_order(below, RULES, reference_price=D(65000)))
