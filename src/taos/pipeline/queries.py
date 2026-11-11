"""Bacaan papan (CLI, Telegram, test): run terbaru, tugas per run, status pemutus."""

import sqlite3
from datetime import datetime

from taos.pipeline.breaker import BreakerState
from taos.pipeline.codec import loads, parse_stamp
from taos.pipeline.model import RunRow, TaskRow
from taos.pipeline.settle import load_breaker

_RUNS = "SELECT id, name, trigger, status, created_at, finished_at FROM pipeline_runs"


def recent_runs(conn: sqlite3.Connection, limit: int = 10) -> list[RunRow]:
    rows = conn.execute(
        _RUNS + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [_run(conn, row) for row in rows]


def get_run(conn: sqlite3.Connection, run_id: str) -> RunRow | None:
    row = conn.execute(_RUNS + " WHERE id = ?", (run_id,)).fetchone()
    return _run(conn, row) if row is not None else None


def _run(conn: sqlite3.Connection, row: tuple[object, ...]) -> RunRow:
    run_id, name, trigger, status, created, finished = row
    counts = {
        str(s): int(n)
        for s, n in conn.execute(
            "SELECT status, COUNT(*) FROM pipeline_tasks WHERE run_id = ? GROUP BY status",
            (run_id,),
        )
    }
    return RunRow(
        id=str(run_id),
        name=str(name),
        trigger=str(trigger),
        status=str(status),
        created_at=datetime.fromisoformat(str(created)),
        finished_at=parse_stamp(finished),
        counts=counts,
    )


def run_tasks(conn: sqlite3.Connection, run_id: str) -> list[TaskRow]:
    rows = conn.execute(
        "SELECT id, run_id, key, kind, status, attempts, max_attempts, error, result, claimed_by,"
        " lease_until, not_before, updated_at FROM pipeline_tasks WHERE run_id = ? ORDER BY rowid",
        (run_id,),
    ).fetchall()
    return [_task(conn, row) for row in rows]


def get_task(conn: sqlite3.Connection, task_id: str) -> TaskRow | None:
    row = conn.execute(
        "SELECT id, run_id, key, kind, status, attempts, max_attempts, error, result, claimed_by,"
        " lease_until, not_before, updated_at FROM pipeline_tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    return _task(conn, row) if row is not None else None


def _task(conn: sqlite3.Connection, row: tuple[object, ...]) -> TaskRow:
    task_id, run_id, key, kind, status, attempts, max_attempts, error, result = row[:9]
    claimed_by, lease_until, not_before, updated = row[9:]
    after = tuple(
        str(k)
        for (k,) in conn.execute(
            "SELECT d.key FROM pipeline_edges e JOIN pipeline_tasks d ON d.id = e.depends_on"
            " WHERE e.task_id = ? ORDER BY d.rowid",
            (task_id,),
        )
    )
    return TaskRow(
        id=str(task_id),
        run_id=str(run_id),
        key=str(key),
        kind=str(kind),
        status=str(status),
        attempts=int(str(attempts)),
        max_attempts=int(str(max_attempts)),
        after=after,
        error=str(error),
        result=loads(str(result)) if result else {},
        claimed_by=str(claimed_by) if claimed_by else None,
        lease_until=parse_stamp(lease_until),
        not_before=parse_stamp(not_before),
        updated_at=datetime.fromisoformat(str(updated)),
    )


def breakers(conn: sqlite3.Connection) -> list[BreakerState]:
    kinds = [str(k) for (k,) in conn.execute("SELECT kind FROM pipeline_breakers ORDER BY kind")]
    return [load_breaker(conn, kind) for kind in kinds]
