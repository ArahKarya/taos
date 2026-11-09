"""Rekonsiliasi berkala F3-3 (#58): order venue vs journal, loop 60 detik, tanpa jaringan di
dalam transaksi journal."""

import logging
import threading
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.domain.types import OrderIntent
from taos.oms.reconcile import RECONCILE_INTERVAL_S, ReconcileLoop, reconcile
from taos.venues.base import OrderRequest
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Any:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _resting(cid: str) -> OrderRequest:
    """Limit beli jauh di bawah pasar: tetap terbuka di venue."""
    return OrderRequest(
        client_order_id=cid, symbol=SYMBOL, side="buy", type="limit", qty=D("0.1"),
        limit_price=D(50),
    )  # fmt: skip


def _latest_diffs(stack: Stack) -> str:
    row = stack.conn.execute(
        "SELECT diffs_json FROM reconciliations ORDER BY at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return str(row[0])


# --- order venue vs journal -----------------------------------------------------------------


def test_unknown_taos_order_at_venue_is_mismatch_and_not_adopted(stack: Stack) -> None:
    # Order ber-awalan TAOS yang tidak ada di journal (journal hilang, profil lain di akun sama).
    stack.venue.place(_resting("taos-ffffff-0123456789ab-e1"))

    assert reconcile(stack.oms) == "mismatch"
    assert "taos-ffffff-0123456789ab-e1" in _latest_diffs(stack)
    assert stack.journal.order_by_client_id("taos-ffffff-0123456789ab-e1") is None
    assert stack.buy("0.1").decision.failed_check == "R5"


def test_operator_order_outside_taos_is_not_a_mismatch(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    # Order manual operator (B22): koinnya milik operator; fill-nya akan terlihat di saldo.
    stack.venue.place(_resting("web_manual_1"))

    with caplog.at_level(logging.WARNING, logger="taos.oms"):
        assert reconcile(stack.oms) == "ok"
    assert "web_manual_1" in caplog.text


def test_journal_order_missing_at_venue_is_mismatch(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.buy("0.1")
    stop_id = stack.journal.stop_order_id("paper", SYMBOL)
    stop = stack.journal.order(stop_id) if stop_id else None
    assert stop is not None
    # Venue tidak mengenal stop itu sama sekali (bukan dibatalkan: hilang).
    hidden = stop.client_order_id
    real_open, real_get = stack.venue.open_orders, stack.venue.get_order
    monkeypatch.setattr(
        stack.venue, "open_orders",
        lambda: tuple(o for o in real_open() if o.client_order_id != hidden),
    )  # fmt: skip
    monkeypatch.setattr(
        stack.venue, "get_order", lambda cid: None if cid == hidden else real_get(cid)
    )

    assert reconcile(stack.oms) == "mismatch"
    assert hidden in _latest_diffs(stack)


def test_order_filled_during_reconcile_is_not_a_false_mismatch(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.buy("0.1")
    real_open = stack.venue.open_orders

    def open_then_trigger() -> Any:
        snapshot = real_open()
        stack.set_price("96.00", "96.02")  # stop terpicu setelah daftar order terbuka diambil
        stack.venue.process_market()
        return snapshot

    monkeypatch.setattr(stack.venue, "open_orders", open_then_trigger)

    assert reconcile(stack.oms) == "ok"
    position = stack.journal.position("paper", SYMBOL)
    assert position is None or position.qty == 0


def test_s6_restart_adopts_sent_order_and_protects_it(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    stack.venue.crash_after_send = True
    stack.venue.lookup_fails = True  # proses 'mati' sebelum status order pasti
    result = stack.buy("0.1")
    assert result.status == "SUBMITTING"

    restarted = make_stack(tmp_path, reuse=stack)
    try:
        # Stop yang dipasang selama rekonsiliasi bukan order 'hilang' di venue.
        assert reconcile(restarted.oms) == "ok"
        orders = restarted.conn.execute("SELECT COUNT(*) FROM paper_orders").fetchone()
        assert orders[0] == 2  # entry sekali (tidak dikirim ulang) + stop proteksi
        position = restarted.journal.position("paper", SYMBOL)
        assert position is not None
        assert position.stop_mode == "native"
    finally:
        restarted.conn.close()


def test_entry_filled_while_offline_gets_stop_without_false_mismatch(stack: Stack) -> None:
    intent = OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="limit", qty=D("0.1"),
        limit_price=D("99.00"), attached_stop_loss=D("97.00"), created_at=stack.clock(),
    )  # fmt: skip
    result = stack.oms.submit(intent)
    assert result.accepted, result.reason
    assert stack.journal.position("paper", SYMBOL) is None
    stack.set_price("98.90", "98.95")
    stack.venue.process_market()  # terisi di venue; OMS belum sinkron (proses 'mati')

    # Stop proteksi dipasang di tengah rekonsiliasi: bukan order 'hilang' di venue.
    assert reconcile(stack.oms) == "ok"
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.stop_mode == "native"


# --- tanpa jaringan di dalam transaksi journal ---------------------------------------------


_VENUE_CALLS = (
    "balances", "market_rules", "place", "cancel", "get_order", "open_orders", "fetch_fills",
    "capabilities", "is_tradable",
)  # fmt: skip


def _guard_venue(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Catat panggilan venue dari OMS saat transaksi journal terbuka.

    Paper venue memakai koneksi yang sama dan memanggil dirinya sendiri di dalam transaksinya;
    panggilan bersarang itu bukan panggilan OMS, jadi diabaikan.
    """
    violations: list[str] = []
    depth = [0]
    for name in _VENUE_CALLS:
        original = getattr(stack.venue, name, None)
        if original is None:
            continue

        def wrapped(*args: Any, _name: str = name, _orig: Callable[..., Any] = original) -> Any:
            if depth[0] == 0 and stack.conn.in_transaction:
                violations.append(_name)
            depth[0] += 1
            try:
                return _orig(*args)
            finally:
                depth[0] -= 1

        monkeypatch.setattr(stack.venue, name, wrapped)
    return violations


def test_no_venue_call_inside_a_journal_transaction(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Satu round-trip meninggalkan dust (fee beli dalam base): entry berikutnya menggabungkannya.
    assert stack.buy("0.06001").accepted
    assert stack.oms.close_position("paper", SYMBOL, origin="operator", reason="exit")
    assert stack.journal.dust_qty("paper", SYMBOL) > 0
    stack.tick(61)
    violations = _guard_venue(stack, monkeypatch)

    assert stack.buy("0.06001").accepted
    assert stack.journal.dust_qty("paper", SYMBOL) == 0
    stack.tick()
    stack.oms.move_stop("paper", SYMBOL, D("98.00"))
    reconcile(stack.oms)
    stack.oms.close_position("paper", SYMBOL, origin="operator", reason="test")
    stack.tick()
    reconcile(stack.oms)

    assert violations == []


# --- loop berkala ---------------------------------------------------------------------------


def test_loop_runs_reconcile_every_interval(stack: Stack) -> None:
    calls: list[str] = []
    loop = ReconcileLoop(stack.oms, clock=stack.clock, run=lambda oms: calls.append("r") or "ok")

    loop.tick()
    stack.clock.advance(RECONCILE_INTERVAL_S - 1)
    loop.tick()
    stack.clock.advance(1)
    loop.tick()

    assert RECONCILE_INTERVAL_S == 60
    assert calls == ["r", "r"]


def test_loop_picks_up_missed_fill_and_unknown_balance(stack: Stack) -> None:
    loop = ReconcileLoop(stack.oms, clock=stack.clock)
    stack.venue.seed_balance("BTC", D("0.5"))  # deposit operator di luar TAOS

    loop.tick()

    assert stack.journal.reconciliation_ok("paper") is False
    assert stack.journal.position("paper", SYMBOL) is None  # tidak diadopsi sebagai posisi


def test_loop_thread_survives_errors(stack: Stack) -> None:
    calls = threading.Semaphore(0)

    def boom(_oms: Any) -> Any:
        calls.release()
        raise RuntimeError("boom")

    loop = ReconcileLoop(stack.oms, clock=stack.clock, run=boom)
    loop.start()
    try:
        assert calls.acquire(timeout=5)
        stack.clock.advance(RECONCILE_INTERVAL_S)
        assert calls.acquire(timeout=5)  # error pertama tidak menghentikan thread
    finally:
        loop.stop()
    assert not loop.alive()


# --- review silang #64 ----------------------------------------------------------------------


def _resting_entry(stack: Stack) -> Any:
    intent = OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="limit", qty=D("0.1"),
        limit_price=D("99.00"), attached_stop_loss=D("97.00"), created_at=stack.clock(),
    )  # fmt: skip
    return stack.oms.submit(intent)


def test_live_order_that_the_journal_calls_expired_is_mismatch_and_cancelled(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    # H2: kirim timeout, venue belum melaporkan order -> journal EXPIRED; order lalu mendarat.
    stack.venue.crash_after_send = True
    real_get = stack.venue.get_order
    monkeypatch.setattr(stack.venue, "get_order", lambda cid: None)
    result = _resting_entry(stack)
    assert result.status == "EXPIRED"
    monkeypatch.setattr(stack.venue, "get_order", real_get)
    cid = stack.journal.order(result.order_id).client_order_id  # type: ignore[union-attr]
    assert [o.client_order_id for o in stack.venue.open_orders()] == [cid]

    assert reconcile(stack.oms) == "mismatch"
    assert cid in _latest_diffs(stack)
    assert stack.venue.open_orders() == ()  # order milik profil ini dibatalkan
    assert stack.buy("0.1").decision.failed_check == "R5"


def test_unresolved_submitting_order_open_at_venue_is_mismatch(stack: Stack) -> None:
    # M3: status belum pasti tidak boleh menghasilkan rekonsiliasi 'ok'.
    stack.venue.crash_after_send = True
    stack.venue.lookup_fails = True
    result = _resting_entry(stack)
    assert result.status == "SUBMITTING"

    assert reconcile(stack.oms) == "mismatch"
    assert "SUBMITTING" in _latest_diffs(stack)


def test_stale_reconciliation_blocks_opening_orders(stack: Stack) -> None:
    # M2: loop rekonsiliasi yang mati tidak boleh membuat 'ok' lama berlaku selamanya.
    assert stack.journal.reconciliation_ok("paper", max_age=timedelta(seconds=180))
    stack.clock.advance(181)

    assert not stack.journal.reconciliation_ok("paper", max_age=timedelta(seconds=180))
    assert stack.journal.reconciliation_ok("paper")  # tanpa batas umur (backtest)
