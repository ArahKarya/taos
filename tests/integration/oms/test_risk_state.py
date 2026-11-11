"""NFR-02: cooldown transient dan pemutus sirkuit OMS bertahan melewati restart.

Restart disimulasikan dengan `make_stack(reuse=...)`: proses lama "mati", OMS baru dirakit di atas
trades.db yang sama.
"""

import json
import logging
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.domain.types import OrderIntent
from taos.oms.risk_state import UNREADABLE_TRIGGER, RiskGuards, restore_guards
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _restart(stack: Stack, tmp_path: Path) -> Stack:
    return make_stack(tmp_path, reuse=stack)


def _stale_rejection(stack: Stack) -> None:
    stack.book.frozen_at = stack.clock()
    stack.clock.advance(30)
    stack.refresh()
    assert stack.buy("0.1").decision.failed_check == "R4"
    stack.book.frozen_at = None
    stack.refresh()


def _policy_rejection(stack: Stack) -> None:
    result = stack.oms.submit(
        OrderIntent(venue="paper", symbol="DOGE/USDT", side="buy", type="market", qty=D(1),
                    attached_stop_loss=D(1), created_at=stack.clock())
    )  # fmt: skip
    assert result.decision.failure_category == "policy"


def _venue_error(stack: Stack) -> None:
    stack.clock.advance(15)  # R14: <= 6 order per menit
    stack.refresh()
    stack.venue.fail_next("place", transient=False)
    assert stack.buy("0.06", stop="99.00").status == "VENUE_REJECTED"


# --- cooldown ------------------------------------------------------------------------------


def test_cooldown_survives_a_restart(stack: Stack, tmp_path: Path) -> None:
    _stale_rejection(stack)

    restarted = _restart(stack, tmp_path)
    try:
        during = restarted.buy("0.1")
        restarted.clock.advance(61)
        restarted.refresh()
        after = restarted.buy("0.1")
    finally:
        restarted.conn.close()

    assert during.decision.failed_check == "COOLDOWN"
    assert after.accepted, after.reason


def test_cooldown_that_expired_during_downtime_is_not_restored(
    stack: Stack, tmp_path: Path
) -> None:
    _stale_rejection(stack)
    stack.clock.advance(61)  # proses mati lebih lama dari cooldown

    restarted = _restart(stack, tmp_path)
    try:
        restarted.refresh()
        result = restarted.buy("0.1")
    finally:
        restarted.conn.close()

    assert result.accepted, result.reason


def test_restored_cooldown_is_capped_when_the_clock_went_backwards(
    stack: Stack, tmp_path: Path
) -> None:
    """Pi tanpa RTC: jam bisa mundur setelah boot; cooldown tidak boleh jadi berjam-jam."""
    _stale_rejection(stack)
    stack.clock.advance(-3600)

    restarted = _restart(stack, tmp_path)
    try:
        restored, at_restart = restarted.oms.snapshot().cooldown_until, restarted.clock()
        restarted.clock.advance(61)
        restarted.refresh()
        after = restarted.buy("0.1")
    finally:
        restarted.conn.close()

    # Tersimpan: sejam lebih ke depan menurut jam yang mundur; dipulihkan: paling lama 60 s.
    assert restored == at_restart + timedelta(seconds=60)
    assert after.accepted, after.reason


def test_restored_cooldown_never_blocks_operator_or_guardian_exits(
    stack: Stack, tmp_path: Path
) -> None:
    assert stack.buy("0.1").accepted
    _stale_rejection(stack)

    restarted = _restart(stack, tmp_path)
    try:
        assert restarted.buy("0.01").decision.failed_check == "COOLDOWN"
        closed = restarted.oms.close_position("paper", SYMBOL, origin="operator", reason="exit")
    finally:
        restarted.conn.close()

    assert closed is not None
    assert closed.accepted, closed.reason


# --- pemutus sirkuit policy ----------------------------------------------------------------


def test_policy_breaker_count_survives_a_restart(stack: Stack, tmp_path: Path) -> None:
    for _ in range(9):
        _policy_rejection(stack)
    assert stack.killswitch.state().global_mode is None

    restarted = _restart(stack, tmp_path)
    try:
        _policy_rejection(restarted)
        state = restarted.killswitch.state()
    finally:
        restarted.conn.close()

    assert state.global_mode == "kill"


def test_policy_rejections_outside_the_window_expire_by_wall_clock(
    stack: Stack, tmp_path: Path
) -> None:
    for _ in range(9):
        _policy_rejection(stack)
    stack.clock.advance(11 * 60)

    restarted = _restart(stack, tmp_path)
    try:
        _policy_rejection(restarted)
        state = restarted.killswitch.state()
        stored = restarted.conn.execute(
            "SELECT value_json FROM risk_state WHERE key = 'policy_rejections'"
        ).fetchone()
    finally:
        restarted.conn.close()

    assert state.global_mode is None
    assert len(json.loads(stored[0])["events"]) == 1


def test_future_policy_timestamps_are_clamped_on_restore(stack: Stack, tmp_path: Path) -> None:
    for _ in range(9):
        _policy_rejection(stack)
    stack.clock.advance(-3600)  # jam mundur: catatan lama kini "di masa depan"

    restarted = _restart(stack, tmp_path)
    try:
        restarted.clock.advance(11 * 60)  # lewat jendela dari waktu restart
        _policy_rejection(restarted)
        state = restarted.killswitch.state()
    finally:
        restarted.conn.close()

    assert state.global_mode is None


# --- pemutus sirkuit venue -----------------------------------------------------------------


def test_venue_error_streak_survives_a_restart(stack: Stack, tmp_path: Path) -> None:
    for _ in range(4):
        _venue_error(stack)

    restarted = _restart(stack, tmp_path)
    try:
        _venue_error(restarted)
        state = restarted.killswitch.state()
    finally:
        restarted.conn.close()

    assert state.venues.get("paper") == "kill"
    assert state.global_mode is None


def test_venue_success_resets_the_persisted_streak(stack: Stack, tmp_path: Path) -> None:
    for _ in range(4):
        _venue_error(stack)
    stack.clock.advance(15)
    stack.refresh()
    assert stack.buy("0.06", stop="99.00").accepted

    restarted = _restart(stack, tmp_path)
    try:
        _venue_error(restarted)
        state = restarted.killswitch.state()
    finally:
        restarted.conn.close()

    assert state.venues.get("paper") is None


# --- kegagalan -----------------------------------------------------------------------------


def test_unreadable_state_kills_opening_orders_but_not_exits(
    stack: Stack, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert stack.buy("0.1").accepted
    stack.conn.execute(
        "INSERT INTO risk_state (scope, key, value_json, updated_at)"
        " VALUES ('paper', 'cooldown_until', 'not json', 'x')"
    )

    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        restarted = _restart(stack, tmp_path)
    try:
        trigger = restarted.conn.execute(
            "SELECT trigger, actor FROM kill_switch_events ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        opening = restarted.buy("0.01")
        closed = restarted.oms.close_position("paper", SYMBOL, origin="agent", reason="exit")
    finally:
        restarted.conn.close()

    assert tuple(trigger) == (UNREADABLE_TRIGGER, "system")
    assert opening.decision.failed_check == "R1"
    assert closed is not None
    assert closed.accepted, closed.reason
    assert "risk state" in caplog.text


def test_failed_write_keeps_the_in_memory_cooldown(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    stack.conn.execute("DROP TABLE risk_state")

    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        _stale_rejection(stack)
        during = stack.buy("0.1")

    assert during.decision.failed_check == "COOLDOWN"
    assert "persisting risk state" in caplog.text


def test_cooldown_row_holds_the_wall_clock_deadline(stack: Stack) -> None:
    _stale_rejection(stack)
    row = stack.conn.execute(
        "SELECT value_json FROM risk_state WHERE scope = 'paper' AND key = 'cooldown_until'"
    ).fetchone()

    until = json.loads(row[0])["until"]
    assert until == (stack.clock() + timedelta(seconds=60)).isoformat()


# --- pemulihan: nilai rusak, transaksi --------------------------------------------------------


def _guards(stack: Stack) -> RiskGuards:
    return restore_guards(stack.conn, "paper", stack.config.risk, stack.killswitch,
                          clock=stack.clock, actor="system")  # fmt: skip


def _store(stack: Stack, key: str, value: str) -> None:
    stack.conn.execute(
        "INSERT OR REPLACE INTO risk_state (scope, key, value_json, updated_at)"
        " VALUES ('paper', ?, ?, 'x')",
        (key, value),
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("cooldown_until", "[]"),
        ("cooldown_until", '{"until": "2026-11-04T03:01:00"}'),
        ("cooldown_until", "{}"),
        ("policy_rejections", '{"events": "2026-11-04T03:00:00+00:00"}'),
        ("policy_rejections", '{"events": ["yesterday"]}'),
        ("venue_errors", '{"streak": -1}'),
        ("venue_errors", '{"streak": "many"}'),
    ],
)
def test_corrupt_values_are_unreadable(stack: Stack, key: str, value: str) -> None:
    _store(stack, key, value)

    guards = _guards(stack)

    assert guards.cooldown_until is None
    assert stack.killswitch.state().global_mode == "kill"
    assert key not in _rows(stack)  # direparasi: restart berikutnya tidak mengunci lagi


def test_unreadable_state_does_not_downgrade_panic(stack: Stack) -> None:
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")
    _store(stack, "cooldown_until", "nope")

    _guards(stack)

    assert stack.killswitch.state().global_mode == "panic"
    assert stack.conn.execute("SELECT COUNT(*) FROM kill_switch_events").fetchone()[0] == 1


def test_failed_kill_after_unreadable_state_is_logged(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _store(stack, "cooldown_until", "nope")

    def broken() -> object:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(stack.killswitch, "state", broken)
    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        guards = _guards(stack)

    assert guards.cooldown_until is None
    assert "activating the kill switch" in caplog.text


def test_save_joins_an_open_transaction_and_rolls_back_with_it(stack: Stack) -> None:
    guards = _guards(stack)
    until = stack.clock() + timedelta(seconds=30)

    stack.conn.execute("BEGIN IMMEDIATE")
    guards.start_cooldown(until)
    stack.conn.execute("ROLLBACK")

    assert _guards(stack).cooldown_until is None
    assert guards.cooldown_until == until  # memori tetap berlaku


def test_failed_statement_rolls_back_its_own_transaction(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    guards = RiskGuards(stack.conn, "paper", clock=lambda: "not a datetime")  # type: ignore[arg-type,return-value]

    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        guards.start_cooldown(stack.clock())

    assert stack.conn.in_transaction is False
    assert guards.cooldown_until == stack.clock()
    assert "persisting risk state cooldown_until failed" in caplog.text


# --- M1 (review B15): reparasi state rusak, gagal baca sementara ------------------------------


def _rows(stack: Stack) -> dict[str, str]:
    rows = stack.conn.execute("SELECT key, value_json FROM risk_state WHERE scope = 'paper'")
    return {str(k): str(v) for k, v in rows.fetchall()}


def _kills(stack: Stack) -> int:
    return stack.conn.execute(
        "SELECT COUNT(*) FROM kill_switch_events WHERE action = 'on'"
    ).fetchone()[0]


def test_corrupt_key_is_dropped_and_readable_keys_are_kept(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(3):
        _policy_rejection(stack)
    _store(stack, "venue_errors", '{"streak": 4}')
    _store(stack, "cooldown_until", "not json")

    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        guards = _guards(stack)

    assert guards.cooldown_until is None
    assert guards.venue_error() is True  # streak 4 yang terbaca tetap dipakai
    assert set(_rows(stack)) == {"policy_rejections", "venue_errors"}
    assert len(json.loads(_rows(stack)["policy_rejections"])["events"]) == 3
    assert stack.killswitch.state().global_mode == "kill"
    assert "dropped unreadable risk state cooldown_until" in caplog.text
    assert "not json" in caplog.text


def test_readable_keys_parsed_before_a_corrupt_one_are_kept(stack: Stack) -> None:
    _stale_rejection(stack)  # cooldown_until terbaca (urutan kunci: cooldown < venue_errors)
    _store(stack, "venue_errors", "garbage")

    guards = _guards(stack)

    assert guards.cooldown_until == stack.clock() + timedelta(seconds=60)
    assert set(_rows(stack)) == {"cooldown_until"}


def test_resume_after_a_repaired_state_stays_resumed_across_restart(
    stack: Stack, tmp_path: Path
) -> None:
    _store(stack, "venue_errors", '{"streak": "many"}')

    first = _restart(stack, tmp_path)
    assert first.killswitch.state().global_mode == "kill"
    first.killswitch.deactivate(actor="operator:cli")
    second = _restart(first, tmp_path)
    try:
        mode = second.killswitch.state().global_mode
        kills = _kills(second)
    finally:
        second.conn.close()

    assert mode is None
    assert kills == 1


class FlakyConnection:
    """Koneksi yang gagal membaca `risk_state` sebanyak `failures` kali (DB terkunci dsb.)."""

    def __init__(self, conn: sqlite3.Connection, failures: int) -> None:
        self._conn = conn
        self.failures = failures

    @property
    def in_transaction(self) -> bool:
        return self._conn.in_transaction

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if sql.startswith("SELECT key, value_json FROM risk_state") and self.failures > 0:
            self.failures -= 1
            raise sqlite3.OperationalError("database is locked")
        return self._conn.execute(sql, params)


def _flaky_guards(stack: Stack, failures: int, sleeps: list[float]) -> RiskGuards:
    flaky = FlakyConnection(stack.conn, failures)
    return restore_guards(flaky, "paper", stack.config.risk, stack.killswitch,  # type: ignore[arg-type]
                          clock=stack.clock, actor="system", sleep=sleeps.append)  # fmt: skip


def test_transient_read_failure_is_retried(stack: Stack) -> None:
    _stale_rejection(stack)
    sleeps: list[float] = []

    guards = _flaky_guards(stack, 1, sleeps)

    assert guards.cooldown_until is not None
    assert len(sleeps) == 1
    assert stack.killswitch.state().global_mode is None


def test_persistent_read_failure_kills_once_without_deleting(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    _stale_rejection(stack)
    before = _rows(stack)
    sleeps: list[float] = []

    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        guards = _flaky_guards(stack, 99, sleeps)

    assert guards.cooldown_until is None
    assert stack.killswitch.state().global_mode == "kill"
    assert _kills(stack) == 1
    assert _rows(stack) == before  # tidak ada yang dihapus: isinya mungkin baik
    assert len(sleeps) == 2  # 3 percobaan
    assert "could not be read" in caplog.text


def test_missing_table_kills_without_raising(stack: Stack) -> None:
    stack.conn.execute("DROP TABLE risk_state")

    guards = restore_guards(stack.conn, "paper", stack.config.risk, stack.killswitch,
                            clock=stack.clock, actor="system", sleep=lambda _s: None)  # fmt: skip

    assert guards.cooldown_until is None
    assert stack.killswitch.state().global_mode == "kill"


def test_failed_repair_is_logged_and_still_kills(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    _store(stack, "cooldown_until", "nope")
    stack.conn.execute(
        "CREATE TRIGGER no_delete BEFORE DELETE ON risk_state BEGIN"
        " SELECT RAISE(ABORT, 'read-only'); END"
    )

    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        _guards(stack)

    assert stack.killswitch.state().global_mode == "kill"
    assert "repairing risk state failed" in caplog.text
