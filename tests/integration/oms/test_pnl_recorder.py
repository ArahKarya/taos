"""Snapshot PnL berkala (F2-10): sumber kurva ekuitas laporan dan dasar R15/R16."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.oms.pnl import PnlRecorder
from tests.integration.oms.stack import Stack, make_stack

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
