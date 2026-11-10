"""Snapshot PnL berkala (F2-10): sumber kurva ekuitas laporan dan dasar R15/R16."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.oms.pnl import PnlRecorder
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path, daily_loss_pct="0.5")
    yield built
    built.conn.close()


def _count(stack: Stack) -> int:
    return stack.conn.execute("SELECT COUNT(*) FROM pnl_snapshots").fetchone()[0]


def test_records_on_first_tick_then_once_per_interval(stack: Stack) -> None:
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)

    recorder.tick()
    stack.clock.advance(30)
    recorder.tick()
    assert _count(stack) == 1
    stack.clock.advance(31)
    recorder.tick()
    assert _count(stack) == 2


def test_daily_loss_limit_trips_once_snapshots_exist(stack: Stack) -> None:
    # Tanpa snapshot, ekuitas awal hari = ekuitas sekarang dan R15 tidak pernah memicu.
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()
    stack.buy("0.15", stop="90.00")
    stack.set_price("60", "60.02")  # rugi sekitar 6 USDT dari 1000 = 0.6% > 0.5%
    stack.tick()

    result = stack.buy("0.1", stop="50.00")

    assert not result.accepted
    assert "R15" in result.decision.kill_triggers
    assert stack.killswitch.state().global_mode == "kill"


def test_daily_loss_trips_kill_without_any_new_order(stack: Stack) -> None:
    """FR-RISK-06 / S2 (#85): harga jatuh, tidak ada order baru -> kill switch tetap aktif."""
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()  # ekuitas awal hari
    stack.buy("0.15", stop="50.00")
    stack.set_price("60", "60.02")
    stack.tick()
    assert stack.killswitch.state().global_mode is None

    stack.tick(61)
    recorder.tick()

    assert stack.killswitch.state().global_mode == "kill"
    trigger = stack.conn.execute(
        "SELECT trigger, actor FROM kill_switch_events ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    assert trigger == ("R15", "system")


def test_loss_limit_does_not_re_record_an_active_kill(stack: Stack) -> None:
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()
    stack.buy("0.15", stop="50.00")
    stack.set_price("60", "60.02")
    for _ in range(3):
        stack.tick(61)
        recorder.tick()

    events = stack.conn.execute("SELECT COUNT(*) FROM kill_switch_events").fetchone()[0]
    assert events == 1


def test_small_loss_does_not_trip(stack: Stack) -> None:
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()
    stack.buy("0.15", stop="50.00")
    stack.set_price("99", "99.02")  # rugi < 0.5%
    stack.tick(61)
    recorder.tick()

    assert stack.killswitch.state().global_mode is None


def _loss(stack: Stack, recorder: PnlRecorder, bid: str) -> None:
    stack.set_price(bid, str(D(bid) + D("0.02")))
    stack.tick(61)
    recorder.tick()


def test_exact_limit_trips(tmp_path: Path) -> None:
    """'Tersentuh' (PRD 8.3): tepat di batas juga memicu."""
    stack = make_stack(tmp_path, daily_loss_pct="0.5")
    try:
        recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
        recorder.tick()
        start = stack.oms.builder.valuation().equity
        stack.buy("0.15", stop="50.00")
        entry_equity = stack.oms.builder.valuation().equity
        # Harga yang membuat ekuitas tepat 0.5% di bawah awal hari.
        target = start * D("0.995")
        position = stack.journal.position("paper", SYMBOL)
        assert position is not None
        bid = (stack.book.bid - (entry_equity - target) / position.qty).quantize(D("0.0001"))
        _loss(stack, recorder, str(bid))
        equity = stack.oms.builder.valuation().equity
        hit = (start - equity) / start * 100 >= D("0.5")
        assert (stack.killswitch.state().global_mode == "kill") is hit
    finally:
        stack.conn.close()


def test_drawdown_from_peak_trips_r16(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, max_drawdown_pct="0.5", daily_loss_pct="50")
    try:
        recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
        recorder.tick()
        stack.buy("0.15", stop="50.00")
        _loss(stack, recorder, "60")
        last = stack.conn.execute(
            "SELECT trigger FROM kill_switch_events ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        assert last == ("R16",)
    finally:
        stack.conn.close()


def test_active_panic_is_not_downgraded(stack: Stack) -> None:
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()
    stack.buy("0.15", stop="50.00")
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")
    _loss(stack, recorder, "60")

    assert stack.killswitch.state().global_mode == "panic"


def test_venue_kill_escalates_to_global(stack: Stack) -> None:
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()
    stack.buy("0.15", stop="50.00")
    stack.killswitch.activate(mode="kill", trigger="operator", actor="operator:cli", venue="paper")
    _loss(stack, recorder, "60")

    assert stack.killswitch.state().global_mode == "kill"


def test_operator_resume_is_not_overridden_the_same_day(stack: Stack) -> None:
    """Operator me-resume dengan sadar: tidak dikunci lagi tiap 60 s (review #86, M1); order
    pembuka tetap ditolak R15 oleh Risk Engine."""
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()
    stack.buy("0.15", stop="50.00")
    _loss(stack, recorder, "60")
    assert stack.killswitch.state().global_mode == "kill"

    stack.killswitch.deactivate(actor="operator:cli")
    _loss(stack, recorder, "59")

    assert stack.killswitch.state().global_mode is None
    refused = stack.buy("0.1", stop="50.00")
    assert not refused.accepted
    assert "R15" in refused.decision.kill_triggers


def test_incomplete_valuation_does_not_kill(stack: Stack) -> None:
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    recorder.tick()
    stack.buy("0.15", stop="50.00")
    stack.set_price("60", "60.02")
    stack.market.quotes.clear()  # posisi tidak bisa dinilai: snapshot dilewati
    stack.clock.advance(61)
    recorder.tick()

    assert stack.killswitch.state().global_mode is None
