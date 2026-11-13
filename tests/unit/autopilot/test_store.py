"""A1 §4: state + keputusan (append-only), kuota per hari WIB, dan aturan menyala lagi."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from taos.autopilot.store import ENABLED, AutopilotStore, Decision, sync_state
from taos.autopilot.view import DISABLED, autopilot_view, day_start
from taos.config.autopilot_schema import AutopilotConfig
from taos.journal import db
from taos.settings.store import Record, SettingsStore

NOW = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)  # 13:00 WIB


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def state_db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def _store(path: Path, clock: Clock | None = None) -> AutopilotStore:
    return AutopilotStore(path, "demo", clock=clock or Clock(NOW))


def test_decisions_are_append_only(state_db: Path) -> None:
    _store(state_db).record(Decision("c1", "hold", "skipped"))
    with closing(db.open_database(state_db, "state")) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE autopilot_decisions SET verdict = 'applied'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM autopilot_decisions")


def test_quota_counts_changing_actions_applied_or_failed_today_wib(state_db: Path) -> None:
    clock = Clock(day_start(NOW) - timedelta(minutes=1))  # 23:59 WIB kemarin
    store = _store(state_db, clock)
    store.record(Decision("c0", "activate", "applied", "a"))
    clock.now = NOW
    for action, verdict in (("activate", "applied"), ("tune", "failed"), ("pause", "applied"),
                            ("tune", "rejected"), ("hold", "skipped"), ("backtest", "applied"),
                            ("backtest", "rejected")):  # fmt: skip
        store.record(Decision("c1", action, verdict, "a"))

    used = store.usage()

    assert (used.actions, used.backtests) == (3, 1)


def test_last_changes_feed_the_cooldown(state_db: Path) -> None:
    store = _store(state_db)
    store.record(Decision("c1", "tune", "rejected", "a"))
    store.record(Decision("c1", "backtest", "applied", "a"))
    store.record(Decision("c1", "pause", "applied", "b"))

    assert store.last_changes() == {"b": NOW}


def test_sync_state_follows_config_and_never_rearms_a_halt(state_db: Path) -> None:
    clock = Clock(NOW)
    store = _store(state_db, clock)

    assert sync_state(store, False).reason == DISABLED
    assert sync_state(store, True).state == "on"
    store.set_state("halted", "kill_switch: global")
    clock.now = NOW + timedelta(hours=1)
    assert sync_state(store, True).state == "halted"  # restart alone does not re-arm

    store.set_state("off", "turned off from the web by alice")
    assert sync_state(store, True).state == "off"


def test_operator_rearms_by_writing_autopilot_enabled(state_db: Path) -> None:
    clock = Clock(NOW)
    store = _store(state_db, clock)
    store.set_state("halted", "drawdown")
    clock.now = NOW + timedelta(minutes=5)
    settings = SettingsStore(state_db, clock=clock)
    settings.record(Record("settings_applied", paths=("risk.max_order_pct",)))
    assert sync_state(store, True).state == "halted"

    settings.record(Record("settings_staged_applied", paths=("autopilot.enabled",)))
    row = sync_state(store, True)

    assert (row.state, row.reason) == ("on", ENABLED)


def test_disabling_in_config_then_enabling_rearms(state_db: Path) -> None:
    store = _store(state_db)
    store.set_state("halted", "drawdown")

    assert sync_state(store, False).state == "off"
    assert sync_state(store, True).state == "on"


def test_view_shape(state_db: Path) -> None:
    store = _store(state_db)
    sync_state(store, True)
    store.record(Decision("c1", "tune", "applied", "ema", {"stop.mult": "1.5"},
                          "tighter", "strategy-activate: activated", "m", "f" * 64))  # fmt: skip
    config = AutopilotConfig(enabled=True)
    with closing(db.open_database(state_db, "state")) as conn:
        conn.execute("INSERT INTO scheduler_jobs (name, schedule, next_run_at, updated_at)"
                     " VALUES ('autopilot', '360m', ?, ?)",
                     ((NOW + timedelta(hours=6)).isoformat(), NOW.isoformat()))  # fmt: skip
        found = autopilot_view(conn, "demo", config, NOW)

    assert found["state"] == "on"
    assert found["next_cycle_at"] == "2026-11-13T12:00:00Z"
    assert found["quota"] == {"actions_used": 1, "actions_max": 5, "backtests_used": 0,
                              "backtests_max": 6}  # fmt: skip
    decisions = found["decisions"]
    assert isinstance(decisions, list)
    assert len(decisions) == 1
    assert decisions[0]["params"] == {"stop.mult": "1.5"}
    assert set(decisions[0]) == {"id", "cycle_id", "at", "action", "strategy", "params",
                                 "reason", "verdict", "detail"}  # fmt: skip


def test_view_without_rows(state_db: Path) -> None:
    with closing(db.open_database(state_db, "state")) as conn:
        found = autopilot_view(conn, "demo", AutopilotConfig(), NOW)

    assert (found["state"], found["reason"], found["since"]) == ("off", DISABLED, None)
    assert found["next_cycle_at"] is None
    assert found["decisions"] == []


def _job(
    state_db: Path, job: str, status: str, at: datetime, requested_by: str = "autopilot"
) -> None:
    with closing(db.open_database(state_db, "state")) as conn, conn:
        conn.execute(
            "INSERT INTO backtest_jobs (id, strategy, mode, params, status, requested_by,"
            " created_at, started_at, finished_at)"
            " VALUES (?, 'a', 'walkforward', '{}', ?, ?, ?, ?, ?)",
            (
                job,
                status,
                requested_by,
                at.isoformat(),
                at.isoformat(),
                (at + timedelta(seconds=6)).isoformat(),
            ),
        )


def test_a_backtest_job_that_failed_gives_its_quota_back(state_db: Path) -> None:
    """Job yang gagal (mis. profil tanpa venue paper, Pi 13 Nov) tidak menghabiskan kuota;
    job selesai/timeout tetap dihitung, begitu juga kegagalan kemarin dan job operator."""
    store = _store(state_db)
    for _ in range(4):
        store.record(Decision("c1", "backtest", "applied", "a"))
    _job(state_db, "bt-1", "failed", NOW)
    _job(state_db, "bt-2", "done", NOW)
    _job(state_db, "bt-3", "timeout", NOW)
    _job(state_db, "bt-4", "failed", day_start(NOW) - timedelta(minutes=1))
    _job(state_db, "bt-5", "failed", NOW, requested_by="alice")

    assert store.usage().backtests == 3


def test_refunds_never_go_below_zero(state_db: Path) -> None:
    store = _store(state_db)
    _job(state_db, "bt-1", "failed", NOW)

    assert store.usage().backtests == 0


def test_only_a_fast_failure_gives_its_quota_back(state_db: Path) -> None:
    """Review M1: kegagalan sesudah lama berjalan sudah memakai mesin; tetap dihitung."""
    store = _store(state_db)
    store.record(Decision("c1", "backtest", "applied", "a"))
    store.record(Decision("c2", "backtest", "applied", "a"))
    with closing(db.open_database(state_db, "state")) as conn, conn:
        for job, seconds in (("bt-fast", 6), ("bt-slow", 600)):
            conn.execute(
                "INSERT INTO backtest_jobs (id, strategy, mode, params, status, requested_by,"
                " created_at, started_at, finished_at) VALUES (?, 'a', 'run', '{}', 'failed',"
                " 'autopilot', ?, ?, ?)",
                (job, NOW.isoformat(), NOW.isoformat(),
                 (NOW + timedelta(seconds=seconds)).isoformat()),
            )  # fmt: skip

    assert store.usage().backtests == 1
