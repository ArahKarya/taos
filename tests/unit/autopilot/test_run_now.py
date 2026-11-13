"""Operator meminta siklus autopilot sekarang (A1 §5.3): hanya `next_run_at` job `autopilot`.

Tidak ada LLM dan tidak ada eksekusi di sini: penjadwal daemon yang menjalankan siklus dengan
semua pagarnya. Ditolak bila autopilot bukan `on`, job belum dijadwalkan, siklus sedang berjalan,
atau siklus jalan/diminta < 10 menit lalu.
"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from taos.autopilot.executor import ALLOWED_STEPS
from taos.autopilot.store import AutopilotStore, Decision
from taos.autopilot.view import JOB_NAME, RUN_NOW_GAP, autopilot_view
from taos.config.autopilot_schema import AutopilotConfig
from taos.journal import db

NOW = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=5)
PLAN = "360m [UTC]"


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


def _conn(path: Path) -> sqlite3.Connection:
    return db.open_database(path, "state")


def _schedule(path: Path, name: str = JOB_NAME, at: datetime = LATER) -> None:
    with closing(_conn(path)) as conn:
        conn.execute("INSERT INTO scheduler_jobs (name, schedule, next_run_at, updated_at)"
                     " VALUES (?, ?, ?, ?)",
                     (name, PLAN, at.isoformat(), NOW.isoformat()))  # fmt: skip


def _ran(path: Path, started: datetime, status: str = "ok", job: str = JOB_NAME) -> None:
    with closing(_conn(path)) as conn:
        conn.execute("INSERT INTO scheduler_runs (job, slot, status, started_at)"
                     " VALUES (?, ?, ?, ?)",
                     (job, started.isoformat(), status, started.isoformat()))  # fmt: skip


def _jobs(path: Path) -> list[tuple[object, ...]]:
    with closing(_conn(path)) as conn:
        return conn.execute("SELECT name, schedule, next_run_at FROM scheduler_jobs"
                            " ORDER BY name").fetchall()  # fmt: skip


def _next(path: Path) -> str:
    return str(next(row[2] for row in _jobs(path) if row[0] == JOB_NAME))


def _on(path: Path, clock: Clock | None = None) -> AutopilotStore:
    store = _store(path, clock)
    store.set_state("on", "enabled in config.yaml")
    _schedule(path)
    return store


def test_the_gap_is_ten_minutes() -> None:
    assert timedelta(minutes=10) == RUN_NOW_GAP


def test_the_autopilot_itself_cannot_ask_for_a_cycle() -> None:
    """Hanya operator: eksekutor autopilot tidak pernah memegang aksi `autopilot-run-now`."""
    assert "autopilot-run-now" not in ALLOWED_STEPS


def test_run_now_moves_only_the_autopilot_next_run_to_now(state_db: Path) -> None:
    store = _on(state_db)
    _schedule(state_db, "daily-report")
    before_state = store.state()
    others = [row for row in _jobs(state_db) if row[0] != JOB_NAME]

    found = store.run_now("web-a-1", "the web by alice@example.com")

    assert (found.ok, found.code, found.at) == (True, "requested", NOW)
    assert datetime.fromisoformat(_next(state_db)) == NOW
    assert [row for row in _jobs(state_db) if row[0] != JOB_NAME] == others
    assert next(row[1] for row in _jobs(state_db) if row[0] == JOB_NAME) == PLAN
    assert store.state() == before_state  # tidak pernah menulis state
    row = store.recent(1)[0]
    assert (row["cycle_id"], row["action"], row["verdict"]) == ("web-a-1", "run_now", "applied")
    assert row["detail"] == "run_now: cycle requested from the web by alice@example.com"


def test_run_now_does_not_use_quota_or_cooldown(state_db: Path) -> None:
    store = _on(state_db)
    store.run_now("cli-1", "the CLI")

    used = store.usage()
    assert (used.actions, used.backtests) == (0, 0)
    assert store.last_changes() == {}


@pytest.mark.parametrize("state", ["off", "halted"])
def test_refused_and_never_rearmed_when_not_on(state_db: Path, state: str) -> None:
    store = _store(state_db)
    store.set_state(state, "kill_switch: x" if state == "halted" else "turned off")  # pyright: ignore[reportArgumentType]
    _schedule(state_db)
    before = store.state()

    found = store.run_now("web-a-1", "the web by alice")

    assert (found.ok, found.code) == (False, "autopilot_not_on")
    assert state in found.detail
    assert store.state() == before
    assert datetime.fromisoformat(_next(state_db)) == LATER
    assert store.recent(5) == []


def test_refused_before_the_autopilot_ever_ran(state_db: Path) -> None:
    found = _store(state_db).run_now("cli-1", "the CLI")

    assert (found.ok, found.code) == (False, "autopilot_not_on")


def test_refused_when_the_daemon_has_not_scheduled_the_job(state_db: Path) -> None:
    store = _store(state_db)
    store.set_state("on", "enabled in config.yaml")

    found = store.run_now("cli-1", "the CLI")

    assert (found.ok, found.code) == (False, "not_scheduled")
    assert _jobs(state_db) == []
    assert store.recent(5) == []


def test_refused_while_a_cycle_is_running(state_db: Path) -> None:
    store = _on(state_db)
    _ran(state_db, NOW - timedelta(minutes=30), "running")

    found = store.run_now("cli-1", "the CLI")

    assert (found.ok, found.code) == (False, "cycle_running")
    assert datetime.fromisoformat(_next(state_db)) == LATER


def test_a_run_stuck_running_for_hours_does_not_block(state_db: Path) -> None:
    """Proses mati di tengah job meninggalkan 'running' selamanya (scheduler.report: > 1 jam)."""
    store = _on(state_db)
    _ran(state_db, NOW - timedelta(hours=2), "running")

    assert store.run_now("cli-1", "the CLI").ok


def test_other_jobs_running_do_not_block(state_db: Path) -> None:
    store = _on(state_db)
    _ran(state_db, NOW - timedelta(minutes=1), "running", job="daily-report")

    assert store.run_now("cli-1", "the CLI").ok


def test_refused_when_a_cycle_ran_less_than_ten_minutes_ago(state_db: Path) -> None:
    store = _on(state_db)
    started = NOW - timedelta(minutes=9)
    _ran(state_db, started)

    found = store.run_now("cli-1", "the CLI")

    assert (found.ok, found.code, found.at) == (False, "too_soon", started + RUN_NOW_GAP)
    assert datetime.fromisoformat(_next(state_db)) == LATER


@pytest.mark.parametrize("status", ["error", "ok"])
def test_allowed_once_the_last_cycle_is_ten_minutes_old(state_db: Path, status: str) -> None:
    store = _on(state_db)
    _ran(state_db, NOW - RUN_NOW_GAP, status)

    assert store.run_now("cli-1", "the CLI").ok


def test_missed_and_skipped_slots_are_not_runs(state_db: Path) -> None:
    store = _on(state_db)
    _ran(state_db, NOW - timedelta(minutes=1), "missed")
    _ran(state_db, NOW - timedelta(minutes=2), "skipped")

    assert store.run_now("cli-1", "the CLI").ok


def test_a_second_request_within_ten_minutes_is_refused(state_db: Path) -> None:
    clock = Clock(NOW)
    store = _on(state_db, clock)
    assert store.run_now("web-a-1", "the web by alice").ok

    clock.now = NOW + timedelta(minutes=9, seconds=59)
    again = store.run_now("web-a-2", "the web by alice")

    assert (again.ok, again.code, again.at) == (False, "too_soon", NOW + RUN_NOW_GAP)
    assert datetime.fromisoformat(_next(state_db)) == NOW
    clock.now = NOW + RUN_NOW_GAP
    assert store.run_now("web-a-3", "the web by alice").ok


def test_other_decision_rows_do_not_count_as_requests(state_db: Path) -> None:
    store = _on(state_db)
    store.record(Decision("c1", "run_now", "rejected", detail="old"))
    store.record(Decision("c1", "hold", "skipped"))

    assert store.run_now("cli-1", "the CLI").ok


def test_view_says_whether_run_now_is_allowed(state_db: Path) -> None:
    store = _on(state_db)
    config = AutopilotConfig(enabled=True)
    with closing(_conn(state_db)) as conn:
        allowed = autopilot_view(conn, "demo", config, NOW)["run_now"]
    store.run_now("cli-1", "the CLI")
    with closing(_conn(state_db)) as conn:
        blocked = autopilot_view(conn, "demo", config, NOW + timedelta(minutes=1))["run_now"]

    assert allowed == {"allowed": True, "code": None, "available_at": None}
    assert blocked == {"allowed": False, "code": "too_soon", "available_at": "2026-11-13T06:10:00Z"}


def test_view_of_an_off_autopilot_is_not_allowed(state_db: Path) -> None:
    config = AutopilotConfig(enabled=False)
    with closing(_conn(state_db)) as conn:
        found = autopilot_view(conn, "demo", config, NOW)["run_now"]

    assert found == {"allowed": False, "code": "autopilot_not_on", "available_at": None}


def test_requests_do_not_crowd_the_decisions_the_llm_sees(state_db: Path) -> None:
    """Review L3: baris `run_now` bukan keputusan autopilot; riwayat untuk LLM tanpa baris itu."""
    clock = Clock(NOW)
    store = _on(state_db, clock)
    store.record(Decision("c1", "hold", "skipped"))
    for minutes in (10, 20, 30):
        clock.now = NOW + timedelta(minutes=minutes)
        assert store.run_now(f"cli-{minutes}", "the CLI").ok

    assert [d["action"] for d in store.recent(1, cycles_only=True)] == ["hold"]
    assert store.recent(1)[0]["action"] == "run_now"  # dashboard tetap melihat permintaan


def test_a_naive_ledger_time_does_not_break_the_view(state_db: Path) -> None:
    """Review L4: baris ledger lama tanpa zona waktu dibaca sebagai UTC, bukan TypeError."""
    store = _on(state_db)
    _ran(state_db, (NOW - timedelta(minutes=5)).replace(tzinfo=None))
    with closing(_conn(state_db)) as conn:
        found = autopilot_view(conn, "demo", AutopilotConfig(enabled=True), NOW)["run_now"]

    assert found == {"allowed": False, "code": "too_soon", "available_at": "2026-11-13T06:05:00Z"}
    assert store.run_now("cli-1", "the CLI").code == "too_soon"


def test_dev_mode_has_no_gap_but_never_overlaps_a_running_cycle(state_db: Path) -> None:
    store = _on(state_db)
    assert store.run_now("cli-1", "the CLI", gap=timedelta(0)).ok
    assert store.run_now("cli-2", "the CLI", gap=timedelta(0)).ok

    _ran(state_db, NOW, "running")
    assert store.run_now("cli-3", "the CLI", gap=timedelta(0)).code == "cycle_running"


def test_the_view_uses_the_dev_mode_gap(state_db: Path) -> None:
    store = _on(state_db)
    store.run_now("cli-1", "the CLI")
    dev = AutopilotConfig(enabled=True, dev_mode=True)
    with closing(_conn(state_db)) as conn:
        found = autopilot_view(conn, "demo", dev, NOW + timedelta(seconds=1))

    assert found["run_now"] == {"allowed": True, "code": None, "available_at": None}
    assert found["dev_mode"] is True


def test_the_gap_comes_from_config_yaml_and_fails_closed(tmp_path: Path) -> None:
    from taos.autopilot.store import configured_gap  # noqa: PLC0415

    dev, plain, broken = tmp_path / "dev.yaml", tmp_path / "plain.yaml", tmp_path / "bad.yaml"
    dev.write_text("autopilot:\n  dev_mode: true\n", encoding="utf-8")
    plain.write_text("autopilot:\n  enabled: false\n", encoding="utf-8")
    broken.write_text("autopilot: [\n", encoding="utf-8")

    assert configured_gap(dev) == timedelta(0)
    assert configured_gap(plain) == RUN_NOW_GAP
    assert configured_gap(broken) == RUN_NOW_GAP
    assert configured_gap(tmp_path / "missing.yaml") == RUN_NOW_GAP


def test_a_real_money_dev_mode_file_never_drops_the_gap(tmp_path: Path) -> None:
    from taos.autopilot.store import configured_gap  # noqa: PLC0415

    real = tmp_path / "real.yaml"
    text = ("mode: live\nvenues:\n  b: {type: ccxt, exchange: binance, testnet: false}\n"
            "autopilot:\n  enabled: false\n  dev_mode: true\n")  # fmt: skip
    real.write_text(text, encoding="utf-8")

    assert configured_gap(real) == RUN_NOW_GAP
