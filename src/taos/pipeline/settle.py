"""Propagasi kesiapan DAG, penutupan run, dan penyimpanan pemutus sirkuit.

Semua fungsi di sini dipanggil DI DALAM transaksi pemanggil (`Board`), sehingga perubahan status
tugas, dependen-nya, run, dan pemutus terjadi atomik.
"""

import sqlite3
from collections.abc import Callable, Iterable
from datetime import datetime

from taos.pipeline.breaker import BreakerState
from taos.pipeline.codec import parse_stamp, stamp
from taos.pipeline.model import OPEN, TERMINAL

DEPENDENCY_FAILED = "a dependency failed or was cancelled"


def readiness(statuses: Iterable[str], *, tolerate_failed: bool) -> str | None:
    """Status baru tugas `pending` dari status dependensinya, atau None (tetap menunggu)."""
    seen = list(statuses)
    if all(s == "done" for s in seen):
        return "ready"
    if tolerate_failed:
        if any(s in OPEN for s in seen):
            return None
        return "ready" if any(s == "done" for s in seen) else "blocked"
    if any(s in TERMINAL and s != "done" for s in seen):
        return "blocked"
    return None


def settle(conn: sqlite3.Connection, task_ids: Iterable[str], now: datetime) -> None:
    """Majukan dependen dari tugas yang baru final; tugas yang terblokir ikut dipropagasi."""
    queue = list(task_ids)
    runs: set[str] = set()
    while queue:
        task_id = queue.pop()
        row = conn.execute("SELECT run_id FROM pipeline_tasks WHERE id = ?", (task_id,)).fetchone()
        if row is not None:
            runs.add(str(row[0]))
        queue.extend(_advance_dependents(conn, task_id, now))
    for run_id in sorted(runs):
        finalize_run(conn, run_id, now)


def _advance_dependents(conn: sqlite3.Connection, task_id: str, now: datetime) -> list[str]:
    blocked: list[str] = []
    children = conn.execute(
        "SELECT t.id, t.tolerate_failed FROM pipeline_edges e"
        " JOIN pipeline_tasks t ON t.id = e.task_id"
        " WHERE e.depends_on = ? AND t.status = 'pending'",
        (task_id,),
    ).fetchall()
    for child, tolerate in children:
        statuses = [
            str(s)
            for (s,) in conn.execute(
                "SELECT d.status FROM pipeline_edges e JOIN pipeline_tasks d ON d.id = e.depends_on"
                " WHERE e.task_id = ?",
                (child,),
            )
        ]
        new = readiness(statuses, tolerate_failed=bool(tolerate))
        if new is None:
            continue
        finished = stamp(now) if new == "blocked" else None
        error = DEPENDENCY_FAILED if new == "blocked" else ""
        conn.execute(
            "UPDATE pipeline_tasks SET status = ?, error = ?, finished_at = ?, updated_at = ?"
            " WHERE id = ? AND status = 'pending'",
            (new, error, finished, stamp(now), child),
        )
        if new == "blocked":
            blocked.append(str(child))
    return blocked


def finalize_run(conn: sqlite3.Connection, run_id: str, now: datetime) -> None:
    """Run selesai bila tidak ada tugas terbuka: `done` bila semua tugas ujung selesai."""
    still_open = conn.execute(
        "SELECT 1 FROM pipeline_tasks WHERE run_id = ? AND status IN ('pending', 'ready',"
        " 'claimed') LIMIT 1",
        (run_id,),
    ).fetchone()
    if still_open is not None:
        return
    sinks = conn.execute(
        "SELECT t.status FROM pipeline_tasks t WHERE t.run_id = ? AND NOT EXISTS"
        " (SELECT 1 FROM pipeline_edges e WHERE e.depends_on = t.id)",
        (run_id,),
    ).fetchall()
    status = "done" if sinks and all(s == "done" for (s,) in sinks) else "failed"
    conn.execute(
        "UPDATE pipeline_runs SET status = ?, finished_at = ? WHERE id = ? AND status = 'running'",
        (status, stamp(now), run_id),
    )


# --- pemutus sirkuit ----------------------------------------------------------------------


def load_breaker(conn: sqlite3.Connection, kind: str) -> BreakerState:
    row = conn.execute(
        "SELECT state, failures, window_start, opened_until, probing FROM pipeline_breakers"
        " WHERE kind = ?",
        (kind,),
    ).fetchone()
    if row is None:
        return BreakerState(kind)
    state, failures, window_start, opened_until, probing = row
    return BreakerState(
        kind=kind,
        state=state,
        failures=int(failures),
        window_start=parse_stamp(window_start),
        opened_until=parse_stamp(opened_until),
        probing=bool(probing),
    )


def save_breaker(conn: sqlite3.Connection, state: BreakerState, now: datetime) -> None:
    conn.execute(
        "INSERT INTO pipeline_breakers (kind, state, failures, window_start, opened_until,"
        " probing, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (kind) DO UPDATE SET"
        " state = excluded.state, failures = excluded.failures,"
        " window_start = excluded.window_start, opened_until = excluded.opened_until,"
        " probing = excluded.probing, updated_at = excluded.updated_at",
        (
            state.kind,
            state.state,
            state.failures,
            stamp(state.window_start) if state.window_start else None,
            stamp(state.opened_until) if state.opened_until else None,
            int(state.probing),
            stamp(now),
        ),
    )


def update_breaker(
    conn: sqlite3.Connection,
    kind: str,
    change: Callable[[BreakerState], BreakerState],
    now: datetime,
) -> BreakerState:
    before = load_breaker(conn, kind)
    after = change(before)
    if after != before:
        save_breaker(conn, after, now)
    return after
