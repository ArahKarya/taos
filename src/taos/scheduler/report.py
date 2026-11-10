"""`taos jobs`: jadwal, run terakhir, dan pemeriksaan slot ganda dari ledger (hanya baca, #71)."""

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from taos.config.profile import ProfilePaths
from taos.oms.journal import WIB


@dataclass(frozen=True)
class JobsReport:
    jobs: tuple[tuple[str, str, str | None], ...]  # nama, jadwal, next_run_at
    runs: tuple[tuple[str, str, str, int, str], ...]  # job, slot, status, attempts, detail
    totals: dict[str, int]
    duplicates: int
    first_run: str | None
    stale_running: int = 0


def jobs_report(paths: ProfilePaths, *, limit: int = 20) -> JobsReport:
    if not paths.state_db.exists():
        raise FileNotFoundError(f"profile '{paths.name}' has no state.db yet")
    conn = sqlite3.connect(f"{paths.state_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        jobs = conn.execute(
            "SELECT name, schedule, next_run_at FROM scheduler_jobs ORDER BY name"
        ).fetchall()
        runs = conn.execute(
            "SELECT job, slot, status, attempts, detail FROM scheduler_runs"
            " ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        totals = dict(conn.execute("SELECT status, COUNT(*) FROM scheduler_runs GROUP BY status"))
        # UNIQUE (job, slot) mencegah ganda di DB; ini memastikan tidak ada slot yang sama
        # tercatat dua kali dengan penulisan berbeda (mis. zona waktu).
        duplicates = conn.execute(
            "SELECT COUNT(*) FROM (SELECT job, datetime(slot) AS s FROM scheduler_runs"
            " GROUP BY job, s HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        first = conn.execute("SELECT MIN(started_at) FROM scheduler_runs").fetchone()[0]
        # Run yang masih 'running' lebih dari 1 jam: proses mati di tengah job (tidak diulang).
        stale = conn.execute(
            "SELECT COUNT(*) FROM scheduler_runs WHERE status = 'running'"
            " AND julianday('now') - julianday(started_at) > 1.0 / 24"
        ).fetchone()[0]
    except sqlite3.OperationalError as exc:
        raise RuntimeError(
            f"state.db has no scheduler tables yet ({exc}); start `taos run` once to migrate"
        ) from None
    finally:
        conn.close()
    return JobsReport(
        tuple((str(n), str(s), None if a is None else str(a)) for n, s, a in jobs),
        tuple((str(j), str(s), str(st), int(at), str(d)) for j, s, st, at, d in runs),
        {str(k): int(v) for k, v in totals.items()},
        int(duplicates),
        None if first is None else str(first),
        int(stale),
    )


def render_jobs(report: JobsReport) -> list[str]:
    lines = ["Jobs:"]
    width = max((len(name) for name, _s, _n in report.jobs), default=10)
    for name, schedule, next_at in report.jobs:
        lines.append(f"  {name.ljust(width)}  {schedule}  next {_wib(next_at)}")
    if not report.jobs:
        lines.append("  (none yet; start `taos run`)")
    lines.append("Recent runs:")
    for job, slot, status, attempts, detail in report.runs:
        tries = f" x{attempts}" if attempts > 1 else ""
        lines.append(f"  {_wib(slot)}  {job}  {status}{tries}  {detail}".rstrip())
    counts = ", ".join(f"{k} {v}" for k, v in sorted(report.totals.items())) or "no runs yet"
    since = f" since {_wib(report.first_run)}" if report.first_run else ""
    lines.append(f"Totals{since}: {counts}; duplicate slots: {report.duplicates}")
    if report.stale_running:
        lines.append(
            f"! {report.stale_running} run(s) stuck in 'running' (daemon stopped mid-job;"
            " those slots are not retried)"
        )
    return lines


def _wib(value: str | None) -> str:
    if value is None:
        return "-"
    return (datetime.fromisoformat(value) + WIB).strftime("%Y-%m-%d %H:%M WIB")
