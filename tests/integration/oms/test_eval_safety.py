"""Temuan review silang #51: jalur evaluasi tidak boleh melemahkan atau memblokir jalur risiko."""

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


def _broken_cost() -> tuple[Decimal, bool]:
    raise RuntimeError("llm_costs unreadable")


def test_failing_cost_ledger_blocks_openings_but_not_exits(stack: Stack) -> None:
    assert stack.buy().accepted
    stack.oms.builder._llm_cost = _broken_cost  # type: ignore[attr-defined]

    opening = stack.buy("0.06")
    assert not opening.accepted
    assert opening.reason.startswith("R17")
    closed = stack.oms.close_position("paper", SYMBOL, origin="operator", reason="exit")
    assert closed is not None
    assert closed.accepted


def test_trade_ledger_failure_never_blocks_fill_booking(stack: Stack) -> None:
    stack.conn.execute("DROP INDEX ux_trades_open")
    stack.conn.execute(
        "CREATE TRIGGER boom BEFORE INSERT ON trades BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )

    assert stack.buy().accepted

    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty > 0  # fill tetap dibukukan, stop tetap terpasang
    assert position.stop_mode == "native"


def test_stale_open_trade_row_does_not_block_a_new_entry(stack: Stack) -> None:
    stack.buy()
    stack.conn.execute("UPDATE positions SET qty = '0'")  # baris trade terbuka jadi basi

    assert stack.buy().accepted
    open_rows = stack.conn.execute("SELECT COUNT(*) FROM trades WHERE closed_at IS NULL")
    assert open_rows.fetchone()[0] == 1


def test_daily_loss_works_even_when_the_recorder_never_ran(stack: Stack) -> None:
    # Tidak ada PnlRecorder: OMS sendiri mencatat ekuitas awal hari sebelum evaluasi pertama.
    stack.buy("0.15", stop="90.00")
    stack.set_price("60", "60.02")
    stack.tick()

    result = stack.buy("0.1", stop="50.00")

    assert not result.accepted
    assert "R15" in result.decision.kill_triggers


def test_missing_quote_snapshot_is_skipped_and_never_trips_kill(stack: Stack) -> None:
    stack.buy()
    del stack.market.quotes[SYMBOL]  # posisi BTC tidak bisa dinilai
    PnlRecorder(stack.oms, clock=stack.clock).tick()

    assert stack.conn.execute("SELECT COUNT(*) FROM pnl_snapshots").fetchone()[0] <= 1
    stack.refresh()
    stack.market.quotes.pop(SYMBOL)
    result = stack.buy("0.01")
    assert not result.accepted
    assert not result.decision.kill_triggers
    assert stack.killswitch.state().global_mode is None


def test_corrupt_pnl_snapshot_never_blocks_an_exit(stack: Stack) -> None:
    assert stack.buy().accepted
    stack.conn.execute("DROP INDEX idx_pnl_snapshots_equity")
    stack.conn.execute(
        "INSERT INTO pnl_snapshots (id, profile, equity, realized, unrealized, llm_cost, at)"
        " VALUES ('bad', 'demo', '1', '0', '0', '0', 'not-a-time')"
    )

    closed = stack.oms.close_position("paper", SYMBOL, origin="operator", reason="exit")

    assert closed is not None


def test_corrupt_trade_row_never_blocks_fill_booking(stack: Stack) -> None:
    stack.buy()
    stack.conn.execute("PRAGMA ignore_check_constraints = ON")
    stack.conn.execute("UPDATE trades SET realized_at_open = 'x'")

    closed = stack.oms.close_position("paper", SYMBOL, origin="operator", reason="exit")

    assert closed is not None
    assert closed.accepted
    assert stack.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]
