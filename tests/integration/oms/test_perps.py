"""F6-1/F6-2 (#103/#104): short dan paper perps lewat OMS (B33/B35/B36)."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.domain.types import OrderIntent
from taos.oms.panic import enforce
from taos.oms.reconcile import reconcile
from taos.venues.base import PerpVenue
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path, perp=True)
    yield built
    built.conn.close()


def _short(
    stack: Stack, qty: str = "0.1", stop: str = "103", leverage: str = "2", **kw: Any
) -> Any:
    intent = OrderIntent(venue="paper", symbol=SYMBOL, side="sell", type="market", qty=D(qty),
                         attached_stop_loss=D(stop), leverage=D(leverage),
                         created_at=stack.clock())  # fmt: skip
    return stack.oms.submit(intent)


def _venue_qty(stack: Stack) -> Decimal:
    venue = stack.venue
    assert isinstance(venue, PerpVenue)
    held = venue.perp_positions()
    return held[SYMBOL].qty if SYMBOL in held else D(0)


def _stop_order(stack: Stack) -> Any:
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    assert stop_id is not None
    return stack.journal.order(stop_id)


def test_short_is_opened_with_a_buy_stop_above_entry(stack: Stack) -> None:
    result = _short(stack)
    assert result.accepted, result.decision.failed_check

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == D("-0.1")
    assert position.side == "short"
    assert position.leverage == D(2)
    assert position.liquidation_price is not None
    assert position.liquidation_price > position.avg_entry
    stop = _stop_order(stack)
    assert (stop.side, stop.type, stop.reduce_only) == ("buy", "stop_market", True)
    assert stop.trigger_price == D(103)
    assert _venue_qty(stack) == D("-0.1")
    assert reconcile(stack.oms) == "ok"


def test_native_stop_closes_the_short_when_price_rises(stack: Stack) -> None:
    _short(stack)
    stack.set_price("103.50", "103.60")
    stack.tick()

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert position.realized_pnl < 0
    trade = stack.conn.execute("SELECT closed_at, realized_pnl FROM trades").fetchone()
    assert trade[0] is not None
    assert D(trade[1]) < 0


def test_closing_a_short_lower_is_a_profit(stack: Stack) -> None:
    _short(stack)
    stack.set_price("95", "95.02")
    stack.tick()

    result = stack.oms.close_position("paper", SYMBOL, origin="agent", reason="take profit")

    assert result is not None
    assert result.accepted
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert position.realized_pnl > 0
    assert _venue_qty(stack) == 0


def test_move_stop_tightens_down_and_refuses_to_loosen(stack: Stack) -> None:
    _short(stack)

    loosen = stack.oms.move_stop("paper", SYMBOL, D(105))
    tighten = stack.oms.move_stop("paper", SYMBOL, D("102.50"))
    inside_spread = stack.oms.move_stop("paper", SYMBOL, D("100.00"))

    assert not loosen.ok
    assert "loosen" in loosen.reason
    assert tighten.ok
    assert not inside_spread.ok
    assert "above the ask" in inside_spread.reason


def test_panic_closes_shorts(stack: Stack) -> None:
    _short(stack)
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

    result = enforce(stack.oms)

    assert result.closed == 1
    assert _venue_qty(stack) == 0
    assert stack.journal.active_orders("paper") == []


def test_funding_is_charged_once_per_hour_and_lands_in_pnl(stack: Stack) -> None:
    stack.book.funding = D("0.0001")
    _short(stack)
    before = stack.journal.position("paper", SYMBOL)
    assert before is not None

    stack.tick()
    stack.tick(5)  # jam yang sama: tidak ditagih lagi

    after = stack.journal.position("paper", SYMBOL)
    assert after is not None
    events = stack.conn.execute("SELECT kind, amount FROM perp_events").fetchall()
    assert [kind for kind, _a in events] == ["funding"]
    received = D(events[0][1])
    assert received > 0  # short menerima saat rate positif
    assert after.realized_pnl == before.realized_pnl + received


def test_liquidation_flattens_the_position(stack: Stack) -> None:
    # Stop di bawah harga likuidasi (R12); harga melompat (gap) jauh melewati keduanya:
    # likuidasi diperiksa sebelum stop terisi.
    assert _short(stack, leverage="3", stop="103").accepted
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.liquidation_price is not None
    liq = position.liquidation_price

    stack.set_price(str(liq + 10), str(liq + D("10.02")))
    stack.tick()

    flat = stack.journal.position("paper", SYMBOL)
    assert flat is not None
    assert flat.qty == 0
    kinds = [r[0] for r in stack.conn.execute("SELECT kind FROM perp_events")]
    assert "liquidation" in kinds
    assert _venue_qty(stack) == 0
    assert stack.journal.active_orders("paper") == []  # stop reduce-only ikut dibatalkan
    assert reconcile(stack.oms) == "ok"


def test_equity_includes_unrealized_pnl(stack: Stack) -> None:
    start = stack.oms.builder.valuation().equity
    _short(stack)
    stack.set_price("90", "90.02")
    stack.tick()

    equity = stack.oms.builder.valuation().equity

    assert equity > start  # short untung saat harga turun


def test_guardian_closes_a_short_when_the_ask_rises(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, perp=True, native_stop=False)
    try:
        _short(stack)
        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.stop_mode == "guardian"
        stack.set_price("102", "102.02")
        stack.tick()
        still = stack.journal.position("paper", SYMBOL)
        assert still is not None
        assert still.qty < 0  # belum tersentuh

        stack.set_price("103.10", "103.12")
        stack.tick()

        closed = stack.journal.position("paper", SYMBOL)
        assert closed is not None
        assert closed.qty == 0
    finally:
        stack.conn.close()


# --- review silang #110 -------------------------------------------------------------------


def test_panic_closes_a_position_that_uses_all_collateral(tmp_path: Path) -> None:
    """H1: penutupan tidak boleh gagal karena saldo bebas habis."""
    stack = make_stack(tmp_path, perp=True, max_order_pct="100", max_asset_exposure_pct="100",
                       max_gross_exposure_pct="100", max_risk_per_trade_pct="3")  # fmt: skip
    try:
        stack.book.depth = D(100_000)
        stack.refresh()
        result = _short(stack, qty="9.9955", stop="102", leverage="1")
        assert result.accepted, result.reason
        assert stack.venue.balances()["USDT"].free < D("0.2")  # < fee penutupan (~0.45)
        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

        enforce(stack.oms)

        assert _venue_qty(stack) == 0
    finally:
        stack.conn.close()


def test_funding_before_a_close_in_the_same_sync_is_kept(stack: Stack) -> None:
    """M1: fill dan event diterapkan menurut waktu; funding tidak hilang saat posisi ditutup."""
    stack.book.funding = D("0.0001")
    _short(stack)
    stack.venue.process_market()  # funding jam ini, belum disinkron OMS
    stack.clock.advance(60)
    cover = OrderIntent(venue="paper", symbol=SYMBOL, side="buy", type="market", qty=D("0.1"),
                        reduce_only=True, origin="operator", created_at=stack.clock())  # fmt: skip
    stack.oms.cancel_reducing("paper", SYMBOL)
    assert stack.oms.submit(cover, role="close").accepted

    stack.oms.sync()  # fill penutupan dan event funding dalam satu putaran

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0
    (amount,) = stack.conn.execute(
        "SELECT amount FROM perp_events WHERE kind = 'funding'"
    ).fetchone()
    assert D(amount) > 0
    fees = sum((D(r[0]) for r in stack.conn.execute("SELECT fee FROM fills")), D(0))
    gross = (D("99.99") - D("100.01")) * D("0.1")  # jual 99.99, beli tutup 100.01
    assert position.realized_pnl == gross - fees + D(amount)  # funding ikut, bukan hilang


def test_order_leverage_above_the_limit_is_refused(stack: Stack) -> None:
    refused = _short(stack, leverage="5")

    assert not refused.accepted
    assert refused.decision.failed_check == "R11"


def test_leverage_on_spot_is_refused(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        refused = stack.buy("0.1", leverage=D(2))

        assert refused.decision.failed_check == "R11"
    finally:
        stack.conn.close()
