"""B56: fee jaringan transaksi on-chain yang mendarat GAGAL dibukukan OMS (PnL, R15, laporan).

Venue tiruan melaporkan `TxFeeEvent`; OMS membukukannya sekali (idempoten lintas sync dan
restart) ke PnL terealisasi posisi simbolnya. Fee yang belum bisa dinilai dicatat tertunda dan
membuat ekuitas "tidak lengkap": order pembuka ditolak sampai fee itu dibukukan.
"""

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.eval import journal as ej
from taos.oms.tx_fees import TxFeeWaiverError, pending_tx_fees, waive_tx_fee
from taos.risk.checks import daily_loss_pct
from taos.risk.snapshot import VenueKind
from taos.venues.base import TxFeeEvent, TxFeeVenue, VenueError
from tests.integration.oms.stack import SYMBOL, FlakyVenue, Stack, make_stack

D = Decimal


class FeeVenue(FlakyVenue):
    """Paper venue yang juga melaporkan fee transaksi gagal (seperti venue Solana live)."""

    events: list[TxFeeEvent] = []  # noqa: RUF012 - diganti per instance oleh _stack
    fetches: list[datetime] = []  # noqa: RUF012

    def fetch_tx_fees(self, since: datetime) -> tuple[TxFeeEvent, ...]:
        self.fetches = [*self.fetches, since]
        return tuple(e for e in self.events if e.at >= since)


def _stack(
    tmp_path: Path, reuse: Stack | None = None, *, kind: VenueKind = "paper", **risk: Any
) -> Stack:
    """`kind="ccxt"`: valuasi live (B23, alokasi + PnL terealisasi), seperti venue Solana live.
    Paper mode hanya boleh order di venue paper (R2), jadi test order memakai "paper"."""
    built = make_stack(tmp_path, reuse=reuse, venue_cls=FeeVenue, venue_kind=kind, **risk)
    venue = built.venue
    assert isinstance(venue, FeeVenue)
    previous = reuse.venue if reuse is not None else None
    venue.events = previous.events if isinstance(previous, FeeVenue) else []
    venue.fetches = []
    return built


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = _stack(tmp_path, daily_loss_pct="0.5")
    yield built
    built.conn.close()


def _event(stack: Stack, amount: str | None = "2.5", *, tx: str = "sig-1", cid: str = "c-x",
           units: int | None = 25_000) -> TxFeeEvent:  # fmt: skip
    return TxFeeEvent(venue="paper", tx_id=tx, client_order_id=cid, symbol=SYMBOL,
                      native_units=units, native_asset="SOL",
                      amount=None if amount is None else D(amount), at=stack.clock())  # fmt: skip


def _emit(stack: Stack, event: TxFeeEvent) -> None:
    venue = stack.venue
    assert isinstance(venue, FeeVenue)
    venue.events = [e for e in venue.events if e.tx_id != event.tx_id] + [event]


def _realized(stack: Stack) -> Decimal:
    return stack.journal.realized_total("paper")


def test_fee_venue_is_recognised() -> None:
    assert issubclass(FeeVenue, TxFeeVenue)


def test_failed_tx_fee_is_booked_into_realized_pnl(stack: Stack) -> None:
    _emit(stack, _event(stack))

    stack.oms.sync()

    assert _realized(stack) == D("-2.5")
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0  # fee tidak pernah mengubah qty posisi
    row = stack.conn.execute("SELECT amount, native_units, booked_at FROM tx_fees").fetchone()
    assert row[0] == "2.5"
    assert row[1] == "25000"
    assert row[2] is not None


def test_same_failed_tx_is_booked_once_across_syncs_and_restarts(
    stack: Stack, tmp_path: Path
) -> None:
    _emit(stack, _event(stack))
    stack.oms.sync()
    stack.oms.sync()
    restarted = _stack(tmp_path, reuse=stack)
    restarted.oms.sync()
    restarted.oms.sync()

    assert _realized(restarted) == D("-2.5")
    assert restarted.conn.execute("SELECT COUNT(*) FROM tx_fees").fetchone()[0] == 1
    restarted.conn.close()


def test_fee_of_an_open_position_is_kept_and_does_not_touch_qty_or_stop(stack: Stack) -> None:
    assert stack.buy("0.1", stop="97.00").accepted
    stack.tick()
    before = stack.journal.position("paper", SYMBOL)
    assert before is not None

    _emit(stack, _event(stack, "1.25"))
    stack.oms.sync()

    after = stack.journal.position("paper", SYMBOL)
    assert after is not None
    assert after.realized_pnl == before.realized_pnl - D("1.25")
    assert (after.qty, after.avg_entry, after.stop_price) == (
        before.qty, before.avg_entry, before.stop_price,
    )  # fmt: skip
    assert stack.journal.stop_order_id("paper", SYMBOL) is not None


def test_fee_reaches_the_daily_loss_figure_and_trips_r15(tmp_path: Path) -> None:
    (tmp_path / "live").mkdir()
    stack = _stack(tmp_path / "live", kind="ccxt", daily_loss_pct="0.5")
    assert stack.oms.record_pnl()  # ekuitas awal hari = 1000
    _emit(stack, _event(stack, "6"))

    stack.oms.sync()

    snap = stack.oms.snapshot()
    assert snap.equity == D(994)
    assert daily_loss_pct(snap) == D("0.6")
    assert stack.oms.record_pnl()
    assert stack.killswitch.state().global_mode == "kill"
    stack.conn.close()


def test_unpriced_fee_is_pending_and_blocks_opening_orders(stack: Stack) -> None:
    _emit(stack, _event(stack, None))
    stack.oms.sync()

    assert _realized(stack) == 0  # tidak pernah ditebak
    assert pending_tx_fees(stack.conn, "paper") == 1
    snap = stack.oms.snapshot()
    assert snap.equity_complete  # ekuitas tetap dinilai: R15/R16 tetap bekerja (review H1a)
    assert snap.pending_tx_fees == {"paper": 1}
    result = stack.buy("0.1")
    assert not result.accepted
    assert result.decision.failed_check == "R5"
    assert "unbooked transaction fee pending" in result.reason

    _emit(stack, _event(stack, "3"))  # harga tersedia lagi
    stack.oms.sync()

    assert _realized(stack) == D(-3)
    assert pending_tx_fees(stack.conn, "paper") == 0
    assert stack.oms.snapshot().pending_tx_fees == {"paper": 0}
    stack.tick(61)  # R5 transient = cooldown biasa (PRD 8.3), sama seperti rekonsiliasi gagal
    assert stack.buy("0.1").accepted


def test_unread_fee_is_pending_until_the_venue_reads_it(stack: Stack) -> None:
    _emit(stack, _event(stack, None, units=None))
    stack.oms.sync()
    assert pending_tx_fees(stack.conn, "paper") == 1

    _emit(stack, _event(stack, "2"))
    stack.oms.sync()

    assert _realized(stack) == D(-2)
    row = stack.conn.execute("SELECT native_units FROM tx_fees").fetchone()
    assert row[0] == "25000"


def test_pending_fee_is_asked_again_even_when_it_is_old(stack: Stack) -> None:
    _emit(stack, _event(stack, None))
    stack.oms.sync()
    stack.clock.advance(timedelta(days=2).total_seconds())
    stack.refresh()

    stack.oms.sync()

    venue = stack.venue
    assert isinstance(venue, FeeVenue)
    assert venue.fetches[-1] <= venue.events[0].at  # tertunda tetap ditanyakan ulang


def test_priced_amount_without_native_units_is_never_booked(stack: Stack) -> None:
    _emit(stack, _event(stack, "2", units=None))

    stack.oms.sync()

    assert _realized(stack) == 0
    assert pending_tx_fees(stack.conn, "paper") == 1


def test_negative_fee_is_refused(stack: Stack) -> None:
    _emit(stack, _event(stack, "-1"))

    stack.oms.sync()

    assert _realized(stack) == 0
    assert stack.conn.execute("SELECT COUNT(*) FROM tx_fees").fetchone()[0] == 0


def test_booked_fee_is_linked_to_its_order_and_counted_in_report_fees(stack: Stack) -> None:
    result = stack.buy("0.1", stop="97.00")
    assert result.accepted
    stack.tick()
    fill_fees = ej.fees(stack.conn, since=stack.clock() - timedelta(hours=1))
    _emit(stack, replace(_event(stack, "0.75"), client_order_id=result.client_order_id or ""))

    stack.oms.sync()

    row = stack.conn.execute("SELECT order_id FROM tx_fees").fetchone()
    assert row[0] == result.order_id
    assert ej.fees(stack.conn, since=stack.clock() - timedelta(hours=1)) == fill_fees + D("0.75")


def test_venue_without_tx_fees_books_nothing(tmp_path: Path) -> None:
    plain = make_stack(tmp_path)
    try:
        plain.oms.sync()
        assert plain.conn.execute("SELECT COUNT(*) FROM tx_fees").fetchone()[0] == 0
        assert plain.oms.snapshot().pending_tx_fees == {"paper": 0}
    finally:
        plain.conn.close()


class BrokenFeeVenue(FeeVenue):
    def fetch_tx_fees(self, since: datetime) -> tuple[TxFeeEvent, ...]:
        raise VenueError("rpc down", transient=True)


def test_fee_venue_error_never_breaks_the_sync(tmp_path: Path) -> None:
    broken = make_stack(tmp_path, venue_cls=BrokenFeeVenue)
    try:
        assert broken.buy("0.1").accepted
        broken.tick()
        assert broken.journal.position("paper", SYMBOL) is not None
        assert broken.conn.execute("SELECT COUNT(*) FROM tx_fees").fetchone()[0] == 0
    finally:
        broken.conn.close()


def test_pending_fee_never_disables_the_loss_limit_kill_switch(stack: Stack) -> None:
    """Review H1a: fee tertunda menahan order pembuka, BUKAN snapshot PnL dan R15/R16."""
    assert stack.oms.record_pnl()  # ekuitas awal hari
    assert stack.buy("0.15", stop="50.00").accepted
    _emit(stack, _event(stack, None))
    stack.set_price("60", "60.02")  # rugi ~0.6% > 0.5%
    stack.tick()
    assert pending_tx_fees(stack.conn, "paper") == 1

    assert stack.oms.record_pnl()

    assert stack.killswitch.state().global_mode == "kill"


def test_zero_fee_closes_a_pending_row_without_touching_positions(stack: Stack) -> None:
    """Review H2: fee payer bukan wallet -> 0; baris tertunda harus tetap ditutup."""
    _emit(stack, _event(stack, None, units=None))
    stack.oms.sync()
    _emit(stack, _event(stack, "0", units=0))

    stack.oms.sync()

    assert pending_tx_fees(stack.conn, "paper") == 0
    assert stack.journal.position("paper", SYMBOL) is None  # tidak ada penulisan posisi


def test_operator_waiver_books_zero_once_with_an_audit_record(stack: Stack) -> None:
    _emit(stack, _event(stack, None, units=None))
    stack.oms.sync()

    first = waive_tx_fee(stack.journal, "paper", "sig-1", actor="operator:cli:test",
                         reason="RPC pruned the history", now=stack.clock())  # fmt: skip
    again = waive_tx_fee(stack.journal, "paper", "sig-1", actor="operator:cli:test",
                         reason="again", now=stack.clock())  # fmt: skip
    _emit(stack, _event(stack, "9"))  # meta terbaca belakangan: tidak dibukukan lagi
    stack.oms.sync()

    assert (first, again) == ("waived", "already waived")
    assert pending_tx_fees(stack.conn, "paper") == 0
    assert _realized(stack) == 0
    row = stack.conn.execute("SELECT amount, native_units FROM tx_fees").fetchone()
    assert row == ("0", "0")
    audit = stack.conn.execute("SELECT tx_id, actor, reason, at FROM tx_fee_waivers").fetchall()
    assert len(audit) == 1
    assert audit[0][:3] == ("sig-1", "operator:cli:test", "RPC pruned the history")


def test_waiver_refuses_a_fee_that_is_not_pending(stack: Stack) -> None:
    _emit(stack, _event(stack, "2"))
    stack.oms.sync()

    with pytest.raises(TxFeeWaiverError, match="not pending"):
        waive_tx_fee(stack.journal, "paper", "sig-1", actor="operator:cli", reason="x",
                     now=stack.clock())  # fmt: skip
    with pytest.raises(TxFeeWaiverError, match="not pending"):
        waive_tx_fee(stack.journal, "paper", "nope", actor="operator:cli", reason="x",
                     now=stack.clock())  # fmt: skip
    with pytest.raises(TxFeeWaiverError, match="reason"):
        waive_tx_fee(stack.journal, "paper", "sig-1", actor="operator:cli", reason=" ",
                     now=stack.clock())  # fmt: skip
    assert _realized(stack) == D(-2)
