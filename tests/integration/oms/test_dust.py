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


def test_dust_missing_at_the_venue_is_dropped_not_merged(stack: Stack) -> None:
    _round_trip(stack)
    # Operator mengonversi dust di exchange: journal masih mencatatnya, venue tidak.
    dust = stack.journal.dust_qty("paper", SYMBOL)
    stack.venue._adjust("BTC", free=-dust)

    stack.tick(61)
    assert stack.buy(QTY).accepted

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == D(QTY) * D("0.999")  # tanpa dust hantu
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    for _ in range(3):
        stack.tick()
    assert stack.journal.stop_order_id("paper", SYMBOL) == stop_id  # stop tidak diganti terus


def test_large_legacy_dust_is_left_recorded(stack: Stack) -> None:
    _round_trip(stack)
    with stack.journal.transaction() as conn:
        conn.execute("UPDATE positions SET dust_qty = '0.5', dust_cost = '0'")
    stack.venue._adjust("BTC", free=D("0.5"))

    stack.tick(61)
    assert stack.buy(QTY).accepted

    assert stack.journal.dust_qty("paper", SYMBOL) == D("0.5")  # ~$50: tidak lewat Risk Engine


def test_legacy_dust_without_cost_is_valued_when_new_dust_arrives(stack: Stack) -> None:
    _round_trip(stack)
    with stack.journal.transaction() as conn:
        conn.execute("UPDATE positions SET dust_cost = '0'")
    legacy = stack.journal.dust_qty("paper", SYMBOL)

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    with stack.journal.transaction() as conn:
        stack.journal._add_dust(conn, position, D("0.00000999"), D("0.001"))

    expected = legacy * D("0.001") / D("0.00000999") + D("0.001")
    assert stack.journal.dust_cost("paper", SYMBOL) == expected
