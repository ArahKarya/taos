"""Siklus trade di journal (F2-10): dibuka saat posisi 0 -> long, ditutup saat kembali flat."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.journal.decimal_codec import from_db
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _trades(stack: Stack) -> list[tuple[Any, ...]]:
    return stack.conn.execute(
        "SELECT symbol, strategy_id, opened_at, closed_at, realized_pnl FROM trades"
        " ORDER BY opened_at, rowid"
    ).fetchall()


def test_entry_opens_a_trade_and_stop_closes_it_with_its_pnl(stack: Stack) -> None:
    assert stack.buy().accepted
    [(symbol, _sid, opened, closed, pnl)] = _trades(stack)
    assert symbol == SYMBOL
    assert opened is not None
    assert closed is None
    assert pnl is None

    stack.set_price("96", "96.02")
    stack.tick()

    [(_s, _sid, _o, closed, pnl)] = _trades(stack)
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert closed is not None
    assert from_db(pnl) == position.realized_pnl  # satu trade: seluruh PnL terealisasi
    assert from_db(pnl) < 0


def test_second_trade_counts_only_its_own_pnl(stack: Stack) -> None:
    stack.buy()
    stack.set_price("96", "96.02")
    stack.tick()
    first_pnl = stack.journal.position("paper", SYMBOL).realized_pnl  # type: ignore[union-attr]

    stack.set_price("99.99", "100.01")
    stack.tick()
    stack.buy()
    stack.set_price("110", "110.02")
    stack.tick()
    assert stack.oms.close_position("paper", SYMBOL, origin="operator", reason="take profit")

    rows = _trades(stack)
    assert len(rows) == 2
    total = stack.journal.position("paper", SYMBOL).realized_pnl  # type: ignore[union-attr]
    assert from_db(rows[1][4]) == total - first_pnl
    assert from_db(rows[1][4]) > 0


def test_adding_to_a_position_does_not_open_a_second_trade(stack: Stack) -> None:
    stack.buy("0.05")
    stack.tick()
    stack.buy("0.05")

    assert len(_trades(stack)) == 1


def test_strategy_owned_entry_is_attributed(stack: Stack) -> None:
    sid = stack.journal.ensure_strategy("demo-strat", "1.0.0", created_by="operator")
    stack.buy(strategy_id=sid)

    [(_s, strategy_id, *_rest)] = _trades(stack)
    assert strategy_id == sid
