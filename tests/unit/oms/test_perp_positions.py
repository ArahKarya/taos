"""F6-1 (#103): matematika posisi perps bertanda (long/short), likuidasi, funding."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from taos.domain.types import Fill, Position, Side
from taos.oms.perp_positions import (
    apply_perp_fill,
    funding_payment,
    liquidation_price,
    margin,
    unrealized,
)

D = Decimal
AT = datetime(2026, 11, 11, tzinfo=UTC)
SYMBOL = "BTC/USDC:USDC"


def fill(side: Side, qty: str, price: str, fee: str = "0") -> Fill:
    fill_id = f"f{side}{qty}{price}"
    return Fill("hl", fill_id, "c", SYMBOL, side, D(qty), D(price), D(fee), "USDC", AT)


def test_open_short_records_negative_qty_and_liquidation_above_entry() -> None:
    update = apply_perp_fill(None, fill("sell", "0.1", "100", "0.05"), venue="hl", leverage=D(3))

    position = update.position
    assert position.qty == D("-0.1")
    assert position.side == "short"
    assert position.avg_entry == D(100)
    assert position.leverage == D(3)
    assert position.liquidation_price == D(100) * (1 + D(1) / 3 - D("0.005"))
    assert update.realized_delta == D("-0.05")  # fee masuk PnL


def test_long_liquidation_is_below_entry() -> None:
    assert liquidation_price(D(100), D(3), True, D("0.005")) == D(100) * (1 - D(1) / 3 + D("0.005"))
    with pytest.raises(ValueError, match="leverage"):
        liquidation_price(D(100), D(0), True, D("0.005"))


def test_adding_to_a_short_averages_the_entry() -> None:
    first = apply_perp_fill(None, fill("sell", "1", "100"), venue="hl", leverage=D(2)).position
    second = apply_perp_fill(first, fill("sell", "1", "110"), venue="hl").position

    assert second.qty == D(-2)
    assert second.avg_entry == D(105)
    assert second.leverage == D(2)


def test_closing_a_short_lower_is_a_profit() -> None:
    short = apply_perp_fill(None, fill("sell", "1", "100"), venue="hl", leverage=D(3)).position

    update = apply_perp_fill(short, fill("buy", "1", "90", "0.1"), venue="hl")

    assert update.realized_delta == D("9.9")  # (90-100) x 1 x -1 - fee
    assert update.position.qty == 0
    assert update.position.side == "flat"
    assert update.position.liquidation_price is None
    assert update.position.leverage is None


def test_partial_close_of_a_long() -> None:
    long = apply_perp_fill(None, fill("buy", "2", "100"), venue="hl", leverage=D(3)).position

    update = apply_perp_fill(long, fill("sell", "0.5", "120"), venue="hl")

    assert update.realized_delta == D(10)
    assert update.position.qty == D("1.5")
    assert update.position.avg_entry == D(100)


def test_flip_is_capped_at_flat() -> None:
    long = apply_perp_fill(None, fill("buy", "1", "100"), venue="hl").position

    update = apply_perp_fill(long, fill("sell", "3", "100"), venue="hl")

    assert update.position.qty == 0


def test_unrealized_margin_and_funding_signs() -> None:
    short = Position("hl", SYMBOL, D(-2), D(100))
    long = Position("hl", SYMBOL, D(2), D(100))

    assert unrealized(short, D(90)) == D(20)
    assert unrealized(long, D(90)) == D(-20)
    assert margin(D(300), D(3)) == D(100)
    assert funding_payment(long, D(100), D("0.0001")) == D("-0.0200")  # long membayar
    assert funding_payment(short, D(100), D("0.0001")) == D("0.0200")  # short menerima
