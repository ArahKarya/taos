"""#58: sinkron berkala di `taos run`. Tanpa ini status stop native tidak pernah diverifikasi ulang
dan guardian menutup setiap posisi ~10 detik setelah dibuka (ditemukan di testnet)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.oms.sync_loop import SyncLoop, sync_interval_s
from tests.integration.oms.stack import SYMBOL, Stack, make_stack


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _run_for(stack: Stack, seconds: int, loop: SyncLoop | None) -> None:
    for _ in range(seconds):
        stack.clock.advance(1)
        stack.refresh()
        if loop is not None:
            loop.tick()
        stack.guardian.tick()


def test_native_stop_stays_verified_while_the_loop_runs(stack: Stack) -> None:
    assert stack.buy("0.1").accepted
    loop = SyncLoop(stack.oms, interval_s=3, clock=stack.clock)

    _run_for(stack, 60, loop)

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty > 0  # guardian tidak menutup posisi yang stopnya sehat


def test_without_the_loop_the_guardian_closes_the_position(stack: Stack) -> None:
    # Mendokumentasikan bug yang diperbaiki: verifikasi stop kedaluwarsa setelah 10 detik.
    assert stack.buy("0.1").accepted

    _run_for(stack, 30, None)

    position = stack.journal.position("paper", SYMBOL)
    assert position is None or position.qty == 0


def test_paper_hook_lets_resting_stops_trigger(stack: Stack) -> None:
    assert stack.buy("0.1", stop="97.00").accepted
    loop = SyncLoop(
        stack.oms, interval_s=3, clock=stack.clock, before_sync=stack.venue.process_market
    )
    stack.set_price("96.50", "96.52")

    stack.clock.advance(3)
    loop.tick()

    position = stack.journal.position("paper", SYMBOL)
    assert position is None or position.qty == 0
    stop_id = stack.conn.execute(
        "SELECT status FROM orders WHERE role = 'protective_stop'"
    ).fetchone()
    assert stop_id[0] == "FILLED"


def test_interval_stays_well_inside_the_stop_timeout() -> None:
    assert sync_interval_s(10) == 3
    assert sync_interval_s(4) == 1
    assert sync_interval_s(1) == 1
    assert sync_interval_s(60) == 3
