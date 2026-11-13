"""A1 §5.3: `run_now` + penjadwal sungguhan: siklus jalan sekali pada tick berikutnya, lalu jadwal
kembali ke interval biasa; permintaan berikutnya ditolak selama siklus itu < 10 menit lalu."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from taos.autopilot.store import AutopilotStore
from taos.autopilot.view import JOB_NAME, next_cycle
from taos.config.profile import init_profile
from taos.journal import db
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job, Scheduler


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _next(state_db: Path) -> str | None:
    with closing(db.open_database(state_db, "state")) as conn:
        return next_cycle(conn)


def test_the_scheduler_runs_the_requested_cycle_once_then_resumes_the_interval() -> None:
    paths = init_profile("demo").paths
    # Ledger penjadwal memakai jam dinding: jam test dimulai dari sekarang agar keduanya sejalan.
    clock = Clock(datetime.now(UTC).replace(microsecond=0))
    store = AutopilotStore(paths.state_db, "demo", clock=clock)
    store.set_state("on", "enabled in config.yaml")
    assert store.run_now("cli-0", "the CLI").code == "not_scheduled"
    slots: list[datetime] = []
    schedule = Schedule.parse("360m")

    def cycle(slot: datetime) -> str:
        slots.append(slot)
        return "ran"

    job = Job(JOB_NAME, schedule, cycle)
    scheduler = Scheduler(paths.state_db, [job], clock=clock, spawn=lambda target, _n: target())
    try:
        scheduler.tick()
        assert slots == []
        regular = _next(paths.state_db)

        clock.now += timedelta(seconds=5)
        asked = store.run_now("cli-1", "the CLI")
        clock.now += timedelta(seconds=1)
        scheduler.tick()
        scheduler.tick()
    finally:
        scheduler.close()

    assert asked.ok
    assert slots == [asked.at]
    assert _next(paths.state_db) == regular  # kembali ke slot interval berikutnya
    again = store.run_now("cli-2", "the CLI")
    assert (again.ok, again.code) == (False, "too_soon")
    state = store.state()
    assert state is not None
    assert state.state == "on"
