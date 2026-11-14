"""Scheduler daemon (FR-SCH-01/02/05): satu thread penjadwal, job berjalan di thread masing-masing.

Urutan per job yang jatuh tempo, dalam satu transaksi state.db: `next_run_at` dimajukan, lalu
slot di-claim di ledger (UNIQUE job+slot). Baru setelah commit job di-dispatch. Jadi crash di
tengah job tidak membuatnya jalan ulang untuk slot yang sama, dan dua scheduler tidak bisa
menjalankan slot yang sama.

Catch-up (FR-SCH-05): bila daemon mati melewati beberapa slot, hanya slot terakhir yang
dipertimbangkan; ia dijalankan sekali bila terlambat ≤ setengah periode (maks 2 jam), selain itu
dicatat `missed`.
"""

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from taos.journal.db import transaction
from taos.obs import activity
from taos.oms.periodic import Periodic, utcnow
from taos.scheduler.ledger import RunLedger
from taos.scheduler.schedule import Schedule, catch_up_window

_log = logging.getLogger("taos.scheduler")
MAX_STEPS = 10_000  # batas pencarian slot terakhir setelah downtime panjang
STOP_TIMEOUT_S = 10

JobRun = Callable[[datetime], str]
Spawn = Callable[[Callable[[], None], str], object]


@dataclass(frozen=True)
class Job:
    name: str
    schedule: Schedule
    run: JobRun
    # Jendela catch-up khusus (mis. laporan harian: sepanjang hari); None = FR-SCH-05 baku.
    catch_up: timedelta | None = None

    def window(self, slot: datetime) -> timedelta:
        return self.catch_up if self.catch_up is not None else catch_up_window(self.schedule, slot)

    @property
    def plan(self) -> str:
        """Teks jadwal + zona waktu: perubahan apa pun memicu perencanaan ulang."""
        return f"{self.schedule.text} [{self.schedule.timezone}]"


def _thread(target: Callable[[], None], name: str) -> threading.Thread:
    thread = threading.Thread(target=target, name=name, daemon=True)
    thread.start()
    return thread


class Scheduler(Periodic):
    def __init__(
        self,
        state_db: Path,
        jobs: Sequence[Job],
        *,
        clock: Callable[[], datetime] = utcnow,
        spawn: Spawn | None = None,
    ) -> None:
        super().__init__("taos-scheduler", interval_s=1, clock=clock)
        self._ledger = RunLedger.open(state_db)
        self._db = threading.Lock()  # koneksi ledger dipakai thread penjadwal dan thread job
        self._jobs = {job.name: job for job in jobs}
        self._spawn: Spawn = spawn or _thread
        self._running: dict[str, object] = {}
        self._active: set[str] = set()
        self._plan()

    @property
    def jobs(self) -> tuple[Job, ...]:
        return tuple(self._jobs.values())

    def close(self) -> None:
        self.stop(STOP_TIMEOUT_S)
        for name, thread in list(self._running.items()):
            if isinstance(thread, threading.Thread):
                thread.join(STOP_TIMEOUT_S)
                if thread.is_alive():
                    _log.warning("job %s still running at shutdown", name)
                    return  # koneksi tetap terbuka untuk thread itu; proses akan berakhir
        self._ledger.close()

    def _plan(self) -> None:
        now = self._clock()
        conn = self._ledger.connection
        with self._db, transaction(conn):
            for job in self._jobs.values():
                row = conn.execute(
                    "SELECT schedule FROM scheduler_jobs WHERE name = ?", (job.name,)
                ).fetchone()
                if row is not None and row[0] == job.plan:
                    continue  # jadwal sama: next_run_at lama dipakai (catch-up setelah restart)
                self._set_next(job, job.schedule.next_after(now), now)

    def _set_next(self, job: Job, next_at: datetime | None, now: datetime) -> None:
        self._ledger.connection.execute(
            "INSERT INTO scheduler_jobs (name, schedule, next_run_at, updated_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET schedule = excluded.schedule,"
            " next_run_at = excluded.next_run_at, updated_at = excluded.updated_at",
            (job.name, job.plan, next_at.isoformat() if next_at else None, now.isoformat()),
        )

    def tick(self) -> None:
        if not self._due():
            return
        now = self._clock()
        for job in self._jobs.values():
            try:
                self._consider(job, now)
            except Exception:
                _log.exception("scheduling job %s failed", job.name)

    def _consider(self, job: Job, now: datetime) -> None:
        with self._db:
            claimed = self._advance(job, now)
        if claimed is not None:
            self._dispatch(job, claimed)

    def _advance(self, job: Job, now: datetime) -> datetime | None:
        """Majukan jadwal dan claim slot dalam satu transaksi; slot yang di-claim, atau None."""
        conn = self._ledger.connection
        row = conn.execute(
            "SELECT next_run_at FROM scheduler_jobs WHERE name = ?", (job.name,)
        ).fetchone()
        if row is None or row[0] is None:
            return None
        first = datetime.fromisoformat(str(row[0]))
        if now < first:
            return None
        slot = _latest_slot(job.schedule, first, now)
        following = job.schedule.next_after(now)  # di luar transaksi: pencarian cron bisa lama
        with transaction(conn):
            self._set_next(job, following, now)
            if slot != first:
                self._ledger.record(job.name, first, "missed", "daemon was not running")
            if now - slot > job.window(slot):
                late = int((now - slot).total_seconds() // 60)
                self._ledger.record(job.name, slot, "missed", f"{late} min late (catch-up window)")
                return None
            if job.name in self._active:
                self._ledger.record(job.name, slot, "skipped", "previous run still active")
                return None
            if not self._ledger.claim_in_transaction(job.name, slot):
                return None
        self._active.add(job.name)
        return slot

    def _dispatch(self, job: Job, slot: datetime) -> None:
        def work() -> None:
            status, detail = "ok", ""
            # Monitor Live: nama job + status; `detail` (teks bebas) tidak dikirim.
            span = activity.start("scheduler", job.name, slot=slot.isoformat(timespec="minutes"))
            try:
                detail = job.run(slot)
            except Exception as exc:
                _log.exception("job %s failed for slot %s", job.name, slot.isoformat())
                status, detail = "error", f"{type(exc).__name__}: {exc}"
                activity.end(span, status, error=type(exc).__name__)
            else:
                activity.end(span, status)
            finally:
                with self._db:
                    self._active.discard(job.name)
                    self._ledger.finish(job.name, slot, status, detail)  # type: ignore[arg-type]

        self._running[job.name] = self._spawn(work, f"taos-job-{job.name}")


def _latest_slot(schedule: Schedule, first: datetime, now: datetime) -> datetime:
    """Slot terakhir ≤ now, mulai dari slot jatuh tempo pertama `first`."""
    slot = first
    for _ in range(MAX_STEPS):
        following = schedule.next_after(slot)
        if following is None or following > now:
            return slot
        slot = following
    return slot
