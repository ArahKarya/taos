"""FR-SCH-02/05: next_run_at maju sebelum dispatch, ledger menolak slot ganda, catch-up (#71)."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.scheduler.ledger import RunLedger
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job, Scheduler

T0 = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class Recorder:
    def __init__(self, *, fail: bool = False) -> None:
        self.slots: list[datetime] = []
        self.fail = fail

    def __call__(self, slot: datetime) -> str:
        self.slots.append(slot)
        if self.fail:
            raise RuntimeError("boom")
        return f"ran {slot.isoformat()}"


@pytest.fixture
def paths() -> ProfilePaths:
    return init_profile("demo").paths


def _inline(target: Callable[[], None], _name: str) -> None:
    target()  # test: jalankan job di thread pemanggil agar deterministik


def _scheduler(
    paths: ProfilePaths, clock: Clock, *jobs: Job, spawn: Callable[..., None] | None = _inline
) -> Scheduler:
    return Scheduler(paths.state_db, jobs, clock=clock, spawn=spawn)  # type: ignore[arg-type]


def _runs(paths: ProfilePaths, job: str) -> list[tuple[str, str]]:
    ledger = RunLedger.open(paths.state_db)
    try:
        return [(r.slot.isoformat(), r.status) for r in reversed(ledger.recent(job=job, limit=100))]
    finally:
        ledger.close()


def test_job_runs_once_per_slot(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=1))
    job = Recorder()
    scheduler = _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job))

    scheduler.tick()  # pertama: jadwal dicatat, slot berikutnya 09:15
    clock.advance(minutes=14)
    scheduler.tick()
    scheduler.tick()
    clock.advance(seconds=30)
    scheduler.tick()

    assert job.slots == [T0 + timedelta(minutes=15)]
    assert _runs(paths, "scan") == [((T0 + timedelta(minutes=15)).isoformat(), "ok")]


def test_restart_in_the_same_slot_does_not_run_twice(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=14, seconds=59))
    job = Recorder()
    first = _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job))
    first.tick()
    clock.advance(seconds=2)
    first.tick()
    first.close()

    second = _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job))
    second.tick()
    clock.advance(seconds=5)
    second.tick()

    assert len(job.slots) == 1


def test_ledger_rejects_a_slot_claimed_elsewhere(paths: ProfilePaths) -> None:
    """Dua proses/thread yang sama-sama mengira slot jatuh tempo: hanya satu yang menang."""
    ledger = RunLedger.open(paths.state_db)
    slot = T0 + timedelta(minutes=15)

    assert ledger.claim("scan", slot)
    assert not ledger.claim("scan", slot)
    ledger.close()


def test_missed_slot_within_catch_up_runs_once_after_restart(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=1))
    job = Recorder()
    _scheduler(paths, clock, Job("scan", Schedule.parse("1h"), job)).tick()  # slot 10:00

    clock.now = T0 + timedelta(hours=1, minutes=20)  # daemon mati 10:00, hidup 10:20
    restarted = _scheduler(paths, clock, Job("scan", Schedule.parse("1h"), job))
    restarted.tick()
    restarted.tick()

    assert job.slots == [T0 + timedelta(hours=1)]  # setengah periode = 30 menit: masih masuk


def test_missed_slot_outside_catch_up_is_skipped_and_recorded(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=1))
    job = Recorder()
    _scheduler(paths, clock, Job("scan", Schedule.parse("1h"), job)).tick()

    clock.now = T0 + timedelta(hours=1, minutes=45)  # 45 menit > setengah periode
    _scheduler(paths, clock, Job("scan", Schedule.parse("1h"), job)).tick()

    assert job.slots == []
    assert _runs(paths, "scan") == [((T0 + timedelta(hours=1)).isoformat(), "missed")]


def test_long_downtime_runs_only_the_latest_slot(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=1))
    job = Recorder()
    _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job)).tick()

    clock.now = T0 + timedelta(hours=3, minutes=2)  # 12 slot terlewat
    _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job)).tick()

    assert job.slots == [T0 + timedelta(hours=3)]
    statuses = [status for _, status in _runs(paths, "scan")]
    assert statuses == ["missed", "ok"]


def test_failed_run_is_recorded_and_next_slot_still_runs(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=1))
    job = Recorder(fail=True)
    scheduler = _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job))
    scheduler.tick()
    clock.advance(minutes=14)
    scheduler.tick()
    clock.advance(minutes=15)
    scheduler.tick()

    assert [status for _, status in _runs(paths, "scan")] == ["error", "error"]
    assert len(job.slots) == 2


def test_overlapping_run_is_skipped(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=1))
    release = threading.Event()
    started = threading.Event()

    def slow(_slot: datetime) -> str:
        started.set()
        release.wait(5)
        return "done"

    scheduler = _scheduler(paths, clock, Job("slow", Schedule.parse("1m"), slow), spawn=None)
    scheduler.tick()
    clock.advance(minutes=1)
    scheduler.tick()
    assert started.wait(2)
    clock.advance(minutes=1)
    scheduler.tick()  # run sebelumnya masih jalan
    release.set()
    scheduler.close()

    assert [status for _, status in _runs(paths, "slow")] == ["ok", "skipped"]


def test_changed_schedule_is_re_planned(paths: ProfilePaths) -> None:
    clock = Clock(T0 + timedelta(minutes=1))
    job = Recorder()
    _scheduler(paths, clock, Job("scan", Schedule.parse("1h"), job)).tick()

    scheduler = _scheduler(paths, clock, Job("scan", Schedule.parse("5m"), job))
    clock.advance(minutes=4)
    scheduler.tick()

    assert job.slots == [T0 + timedelta(minutes=5)]


def test_one_off_job_runs_once_and_retires(paths: ProfilePaths) -> None:
    clock = Clock(T0)
    job = Recorder()
    once = Schedule.parse("2026-11-10T16:10:00+07:00")  # 09:10 UTC
    scheduler = _scheduler(paths, clock, Job("once", once, job))
    scheduler.tick()
    clock.advance(minutes=10)
    scheduler.tick()
    clock.advance(hours=5)
    scheduler.tick()

    assert job.slots == [T0 + timedelta(minutes=10)]


def test_stale_next_run_at_cannot_rerun_a_finished_slot(paths: ProfilePaths) -> None:
    """Proses kedua dengan pandangan basi (next_run_at belum maju): ledger tetap menolak."""
    clock = Clock(T0 + timedelta(minutes=1))
    job = Recorder()
    first = _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job))
    first.tick()
    clock.advance(minutes=14)
    first.tick()
    slot = T0 + timedelta(minutes=15)
    ledger = RunLedger.open(paths.state_db)
    ledger.connection.execute(
        "UPDATE scheduler_jobs SET next_run_at = ? WHERE name = 'scan'", (slot.isoformat(),)
    )
    ledger.close()

    _scheduler(paths, clock, Job("scan", Schedule.parse("15m"), job)).tick()

    assert job.slots == [slot]
