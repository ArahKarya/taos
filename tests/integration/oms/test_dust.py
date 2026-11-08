"""#50: dust spot tidak menumpuk tanpa batas; digabung ke entry berikutnya dengan biaya asalnya."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.oms.reconcile import reconcile
from tests.integration.oms.stack import RULES, SYMBOL, Stack, make_stack

D = Decimal
QTY = "0.06001"  # 0.06001 x 0.999 = 0.05994999 BTC: sisa di bawah satu lot setiap trade


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _round_trip(stack: Stack) -> None:
    stack.set_price("99.99", "100.01")
    stack.tick(61)  # di bawah batas laju R14
    assert stack.buy(QTY).accepted
    closed = stack.oms.close_position("paper", SYMBOL, origin="operator", reason="exit")
    assert closed is not None
    assert closed.accepted


def test_dust_stays_below_one_lot_across_many_trades(stack: Stack) -> None:
    for _ in range(15):
        _round_trip(stack)

    dust = stack.journal.dust_qty("paper", SYMBOL)
    assert dust < RULES.lot_size  # tanpa perbaikan: 15 x 0.00000999 = 0.00014985
    assert reconcile(stack.oms) in {"ok", "dust_only"}


def test_dust_is_merged_into_the_next_entry_and_sold_with_it(stack: Stack) -> None:
    _round_trip(stack)
    first_dust = stack.journal.dust_qty("paper", SYMBOL)
    assert first_dust > 0

    stack.tick(61)
    assert stack.buy(QTY).accepted
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == D(QTY) * D("0.999") + first_dust
    assert stack.journal.dust_qty("paper", SYMBOL) == 0


def test_realized_pnl_charges_the_cost_of_merged_dust(stack: Stack) -> None:
    for _ in range(12):
        _round_trip(stack)

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    quote = stack.venue.balances()["USDT"].total
    dust_cost = stack.journal.dust_cost("paper", SYMBOL)
    # Kas berubah = PnL terealisasi - biaya dust yang masih tersisa (belum terjual).
    assert abs((quote - 1000) - (position.realized_pnl - dust_cost)) < D("1e-18")
