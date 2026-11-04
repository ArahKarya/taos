import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from taos.journal import db
from taos.risk.breakers import PolicyRejectionBreaker, VenueErrorBreaker
from taos.risk.killswitch import KillSwitchStore

T0 = datetime(2026, 11, 4, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[KillSwitchStore]:
    conn = db.open_database(tmp_path / "trades.db", "trades")
    yield KillSwitchStore(conn, clock=lambda: T0)
    conn.close()


def test_initially_off(store: KillSwitchStore) -> None:
    state = store.state()

    assert state.global_mode is None
    assert state.active_for("paper") is None


def test_global_kill_and_resume(store: KillSwitchStore) -> None:
    store.activate(mode="kill", trigger="operator", actor="operator:cli")

    assert store.state().active_for("paper") == "kill"

    store.deactivate(actor="operator:cli")
    assert store.state().global_mode is None


def test_venue_scope_is_isolated(store: KillSwitchStore) -> None:
    store.activate(mode="panic", trigger="breaker", actor="system", venue="binance")

    state = store.state()
    assert state.active_for("binance") == "panic"
    assert state.active_for("paper") is None


def test_panic_outranks_kill(store: KillSwitchStore) -> None:
    store.activate(mode="kill", trigger="R15", actor="system")
    store.activate(mode="panic", trigger="operator", actor="operator:cli")

    assert store.state().global_mode == "panic"


def test_only_operator_can_deactivate(store: KillSwitchStore) -> None:
    store.activate(mode="kill", trigger="R16", actor="system")

    for actor in ("agent", "guardian", "system", "strategy:x"):
        with pytest.raises(PermissionError, match="operator"):
            store.deactivate(actor=actor)
    assert store.state().global_mode == "kill"


def test_events_are_append_only_history(store: KillSwitchStore, tmp_path: Path) -> None:
    store.activate(mode="kill", trigger="R15", actor="system")
    store.deactivate(actor="operator:cli")
    store.activate(mode="kill", trigger="breaker", actor="system", venue="paper")

    conn = sqlite3.connect(tmp_path / "trades.db")
    rows = conn.execute(
        "SELECT scope, venue, action, trigger FROM kill_switch_events ORDER BY rowid"
    ).fetchall()
    conn.close()
    assert rows == [
        ("global", None, "on", "R15"),
        ("global", None, "off", "operator"),
        ("venue", "paper", "on", "breaker"),
    ]


def test_policy_breaker_window() -> None:
    breaker = PolicyRejectionBreaker()

    tripped = [breaker.record(T0 + timedelta(minutes=i)) for i in range(9)]
    assert not any(tripped)
    assert breaker.record(T0 + timedelta(minutes=9))  # 10 dalam 10 menit

    slow = PolicyRejectionBreaker()
    assert not any(slow.record(T0 + timedelta(minutes=2 * i)) for i in range(15))


def test_venue_error_breaker_counts_streaks() -> None:
    breaker = VenueErrorBreaker()

    assert not any(breaker.record_error("paper") for _ in range(4))
    breaker.record_success("paper")
    assert not any(breaker.record_error("paper") for _ in range(4))
    assert breaker.record_error("paper")
    assert not breaker.record_error("binance")
