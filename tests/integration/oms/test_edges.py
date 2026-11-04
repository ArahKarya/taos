import threading
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.domain.types import OrderIntent
from taos.oms.reconcile import reconcile
from taos.venues.base import VenueError
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Any:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def test_stop_cancelled_at_venue_is_replaced(stack: Stack) -> None:
    stack.buy("0.1")
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    assert stop is not None
    stack.venue.cancel(stop.client_order_id)  # stop hilang di venue (mis. dibatalkan manual)

    stack.oms.sync()

    new_id = stack.journal.stop_order_id("paper", SYMBOL)
    replacement = stack.journal.order(new_id) if new_id else None
    assert replacement is not None
    assert replacement.id != stop.id
    assert replacement.status == "SUBMITTED"


def test_lost_stop_that_cannot_be_replaced_leads_to_close(stack: Stack) -> None:
    stack.buy("0.1")
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    assert stop is not None
    stack.venue.stop_failures = 999
    stack.venue.cancel(stop.client_order_id)

    stack.tick(1)  # stop hilang terdeteksi, 3 kali gagal dipasang -> guardian + tutup market

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0


def test_guardian_without_price_does_nothing(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, native_stop=False)
    try:
        stack.buy("0.05")
        stack.guardian_feed._quotes.clear()

        stack.guardian.tick()

        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.qty > 0
    finally:
        stack.conn.close()


def test_guardian_thread_runs_ticks(stack: Stack) -> None:
    ticked = threading.Event()
    original = stack.guardian.tick

    def tick() -> None:
        original()
        ticked.set()

    stack.guardian.tick = tick  # type: ignore[method-assign]
    stack.guardian.start()
    stack.guardian.start()  # idempoten
    try:
        assert ticked.wait(3)
    finally:
        stack.guardian.stop()


def test_cancel_marks_order_cancelled(stack: Stack) -> None:
    intent = OrderIntent(
        venue="paper",
        symbol=SYMBOL,
        side="buy",
        type="limit",
        qty=D("0.1"),
        limit_price=D(95),
        attached_stop_loss=D(92),
        created_at=stack.clock(),
    )
    result = stack.oms.submit(intent)
    assert result.client_order_id is not None

    ack = stack.oms.cancel(result.client_order_id)

    order = stack.journal.order_by_client_id(result.client_order_id)
    assert ack.accepted
    assert order is not None
    assert order.status == "CANCELLED"


def test_permanent_venue_error_rejects_order(stack: Stack) -> None:
    def broken(_order: object) -> object:
        raise VenueError("bad request", transient=False)

    stack.venue.place = broken  # type: ignore[method-assign]

    result = stack.buy("0.1")

    assert result.status == "VENUE_REJECTED"
    assert not result.accepted


def test_repeated_venue_errors_kill_the_venue(stack: Stack) -> None:
    def broken(_order: object) -> object:
        raise VenueError("down", transient=False)

    stack.venue.place = broken  # type: ignore[method-assign]
    for _ in range(5):
        stack.buy("0.1")

    assert stack.killswitch.state().venues.get("paper") == "kill"


def test_engine_error_is_a_rejection(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_args: object) -> object:
        raise RuntimeError("bug")

    monkeypatch.setattr(stack.oms._engine, "evaluate", explode)

    result = stack.buy("0.1")

    assert not result.accepted
    assert result.decision.failed_check == "ENGINE"


def test_snapshot_error_is_a_rejection(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(**_kwargs: object) -> object:
        raise RuntimeError("cache down")

    monkeypatch.setattr(stack.oms.builder, "build", explode)

    result = stack.buy("0.1")

    assert result.decision.failed_check == "ENGINE"
    assert "snapshot" in result.decision.reason


def test_position_without_stop_price_is_closed(stack: Stack) -> None:
    stack.buy("0.1")
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    with stack.journal.transaction() as conn:
        stack.journal.save_position(conn, replace(position, stop_price=None, stop_mode=None))
    stack.oms.cancel_reducing("paper", SYMBOL)

    stack.oms.protect("paper", SYMBOL)

    closed = stack.journal.position("paper", SYMBOL)
    assert closed is not None
    assert closed.qty == 0


def test_close_without_position_is_noop(stack: Stack) -> None:
    assert stack.oms.close_position("paper", SYMBOL, origin="operator", reason="x") is None


def test_record_pnl_and_snapshot(stack: Stack) -> None:
    stack.buy("0.1")
    stack.oms.record_pnl()

    snapshot = stack.oms.snapshot()
    day_start, peak = stack.journal.day_start_and_peak(stack.clock())

    assert day_start is not None
    assert peak is not None
    assert snapshot.equity > D(990)
    assert len(snapshot.active_orders) == 1  # stop proteksi


def test_reconcile_error_is_recorded(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode() -> object:
        raise RuntimeError("venue exploded")

    monkeypatch.setattr(stack.venue, "balances", explode)

    assert reconcile(stack.oms) == "error"
    assert not stack.journal.reconciliation_ok("paper")


def test_reconcile_dust_only(stack: Stack) -> None:
    stack.venue.seed_balance("BTC", D("0.000001"))

    assert reconcile(stack.oms) == "dust_only"
    assert stack.journal.reconciliation_ok("paper")


def test_fetch_fill_error_does_not_break_sync(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(_since: object) -> object:
        raise VenueError("down", transient=True)

    monkeypatch.setattr(stack.venue, "fetch_fills", down)

    stack.oms.sync()  # tidak melempar


def test_unknown_fill_is_ignored(stack: Stack) -> None:
    stack.venue.place(  # order langsung ke venue, di luar OMS
        __import__("taos.venues.base", fromlist=["OrderRequest"]).OrderRequest(
            "foreign-1", SYMBOL, "buy", "market", D("0.1")
        )
    )

    stack.oms.sync()

    assert stack.journal.position("paper", SYMBOL) is None


def test_valuation_without_quote_uses_entry_price(stack: Stack) -> None:
    stack.buy("0.1")
    del stack.market.quotes[SYMBOL]

    valuation = stack.oms.builder.valuation()

    assert valuation.equity > D(990)  # BTC dinilai di harga masuk, bukan nol


def test_symbol_without_market_rules_is_rejected(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        allowlist = {"paper": [SYMBOL, "ETH/USDT"]}
        risk = stack.config.risk.model_copy(update={"allowlist": allowlist})
        stack.oms.builder._config = stack.config.model_copy(update={"risk": risk})
        intent = OrderIntent(
            venue="paper",
            symbol="ETH/USDT",
            side="buy",
            type="market",
            qty=D("0.1"),
            attached_stop_loss=D(97),
            created_at=stack.clock(),
        )

        result = stack.oms.submit(intent)

        assert not result.accepted
        assert "ETH/USDT" not in stack.oms.snapshot().market_rules  # tanpa aturan -> R6 menolak
    finally:
        stack.conn.close()


def test_active_order_without_reference_price_fails_closed(stack: Stack) -> None:
    stack.buy("0.1")
    stack.conn.execute("UPDATE orders SET price_ref = NULL")
    stack.conn.execute("UPDATE order_intents SET trigger_price = NULL WHERE type = 'stop_market'")

    result = stack.buy("0.05")

    assert result.decision.failed_check == "ENGINE"


def test_transaction_rolls_back_on_error(stack: Stack) -> None:
    def write_then_fail() -> None:
        with stack.journal.transaction() as conn:
            conn.execute(
                "INSERT INTO pnl_snapshots (id, profile, equity, realized, unrealized,"
                " llm_cost, at) VALUES ('x', 'demo', '1', '0', '0', '0', '2026')"
            )
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        write_then_fail()

    assert stack.conn.execute("SELECT COUNT(*) FROM pnl_snapshots").fetchone()[0] == 0


def test_dust_accumulates_separately(stack: Stack) -> None:
    stack.buy("0.1")
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    with stack.journal.transaction() as conn:
        stack.journal.save_position(conn, position, dust_qty=D("0.00001"))
        stack.journal.save_position(conn, position, dust_qty=D("0.00002"))

    dust = stack.conn.execute("SELECT dust_qty FROM positions").fetchone()[0]
    assert dust == "0.00003"


def test_guardian_survives_check_errors(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    stack.buy("0.1")

    def explode(_position: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(stack.guardian, "_check", explode)

    stack.guardian.tick()  # dicatat, tidak melempar
