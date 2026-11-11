"""Jalur error penegakan kill switch: satu kegagalan tidak boleh menghentikan sisa penegakan
(sync gagal, cancel melempar, penutupan satu simbol melempar), dan panic hanya untuk venue-nya."""

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.domain.types import OrderIntent
from taos.oms.oms import SubmitResult
from taos.oms.panic import enforce, open_positions
from taos.oms.state_machine import ACTIVE
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Any:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _resting_buy(stack: Stack, price: str) -> SubmitResult:
    intent = OrderIntent(
        venue="paper",
        symbol=SYMBOL,
        side="buy",
        type="limit",
        qty=D("0.1"),
        limit_price=D(price),
        attached_stop_loss=D(price) - 3,
        created_at=stack.clock(),
    )
    result = stack.oms.submit(intent)
    assert result.accepted, result.reason
    return result


def _status(stack: Stack, result: SubmitResult) -> str:
    record = stack.journal.order(result.order_id) if result.order_id else None
    assert record is not None
    return record.status


def _fail_first(original: Callable[..., Any], error: Exception) -> Callable[..., Any]:
    calls: list[int] = []

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise error
        return original(*args, **kwargs)

    return wrapper


def test_panic_still_closes_when_the_pre_panic_sync_fails(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.buy("0.1")
    monkeypatch.setattr(stack.oms, "sync", _fail_first(stack.oms.sync, RuntimeError("venue down")))
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

    result = enforce(stack.oms)

    assert result.mode == "panic"
    assert result.closed == 1
    assert open_positions(stack.oms) == 0


def test_one_cancel_that_raises_does_not_stop_the_others(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _resting_buy(stack, "95")
    second = _resting_buy(stack, "94")
    monkeypatch.setattr(stack.oms, "cancel", _fail_first(stack.oms.cancel, OSError("timeout")))
    stack.killswitch.activate(mode="kill", trigger="operator", actor="operator:cli")

    result = enforce(stack.oms)

    assert result.cancelled == 1
    statuses = {_status(stack, first), _status(stack, second)}
    assert "CANCELLED" in statuses
    assert statuses - {"CANCELLED"} <= set(ACTIVE)  # yang gagal dicoba lagi di poll berikut

    monkeypatch.undo()
    assert enforce(stack.oms).cancelled == 1
    assert {_status(stack, first), _status(stack, second)} == {"CANCELLED"}


def test_one_close_that_raises_does_not_stop_the_others(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.buy("0.1")
    broken = "AAA/USDT"  # urut lebih dulu dari BTC/USDT: kegagalannya terjadi sebelum BTC
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    with stack.journal.transaction() as conn:
        stack.journal.save_position(conn, replace(position, symbol=broken, stop_mode="guardian"))
    original = stack.oms.close_position

    def close(venue: str, symbol: str, **kwargs: Any) -> Any:
        if symbol == broken:
            raise KeyError(symbol)  # mis. aturan pasar simbol itu tidak bisa diambil
        return original(venue, symbol, **kwargs)

    monkeypatch.setattr(stack.oms, "close_position", close)
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

    result = enforce(stack.oms)

    assert result.closed == 1
    btc = stack.journal.position("paper", SYMBOL)
    assert btc is not None
    assert btc.qty == 0


def test_venue_scoped_panic_leaves_other_venues_positions_alone(stack: Stack) -> None:
    stack.buy("0.1")
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    with stack.journal.transaction() as conn:
        stack.journal.save_position(conn, replace(position, venue="other"))
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

    result = enforce(stack.oms)

    assert result.closed == 1
    other = stack.journal.position("other", SYMBOL)
    assert other is not None
    assert other.qty == position.qty  # panic venue paper tidak mengirim order untuk venue lain
    assert open_positions(stack.oms) == 0
