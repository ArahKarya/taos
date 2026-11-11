"""Bagian "Papan pipeline" dashboard (B46 + B49): bacaan state.db lewat koneksi `mode=ro`.

Hanya SELECT, lewat pembaca papan yang sama dengan `taos board` (`taos.pipeline.queries`). State.db
yang belum ada atau belum dimigrasi berarti "belum ada", bukan kotak error; DB yang sibuk hanya
mengosongkan bagian ini, profil lainnya tetap tampil. Usulan sintesis selalu berlabel
"usulan, bukan order" (tidak pernah order) dan di-escape oleh renderer.
"""

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from taos.dashboard import fmt, readonly
from taos.dashboard.views import BoardRunView, BoardTaskView, BoardView, BreakerView
from taos.pipeline.codec import loads
from taos.pipeline.model import PROPOSAL_LABEL, RunRow
from taos.pipeline.queries import breakers, recent_runs, run_tasks

RUNS = 5
PROPOSAL_MAX = 2000
NOT_CREATED = "belum ada (state.db belum dibuat; jalankan taos run sekali)"
NOT_MIGRATED = "belum ada (tabel papan belum dimigrasi; jalankan taos run sekali)"
NO_RUNS = "belum ada run"
_ORDER = ("done", "claimed", "ready", "pending", "failed", "blocked", "cancelled")


def read_board(
    state_db: Path,
    now: datetime,
    *,
    timeout_s: float = readonly.DEFAULT_TIMEOUT_S,
    runs: int = RUNS,
) -> BoardView:
    try:
        conn = readonly.open_readonly(state_db, timeout_s=timeout_s)
    except FileNotFoundError:
        return BoardView(note=NOT_CREATED)
    except sqlite3.Error as exc:
        return BoardView(note=_unreadable(exc))
    with closing(conn):
        try:
            return _read(conn, now, runs)
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return BoardView(note=NOT_MIGRATED)
            return BoardView(note=_unreadable(exc))
        except sqlite3.Error as exc:
            return BoardView(note=_unreadable(exc))


def _unreadable(exc: sqlite3.Error) -> str:
    # Pesan sqlite tidak memuat path; hanya tipe dan teks singkatnya.
    return f"papan tidak terbaca saat ini: {type(exc).__name__}: {str(exc)[:120]}"


def _read(conn: sqlite3.Connection, now: datetime, limit: int) -> BoardView:
    rows = recent_runs(conn, limit)
    proposal, run_id, at = _latest_proposal(conn)
    return BoardView(
        available=True,
        note="" if rows else NO_RUNS,
        runs=tuple(_run(r, now) for r in rows),
        tasks=_tasks(conn, rows),
        breakers=_breakers(conn),
        proposal=proposal,
        proposal_run=run_id,
        proposal_at=at,
        proposal_label=PROPOSAL_LABEL if proposal else "",
    )


def _run(run: RunRow, now: datetime) -> BoardRunView:
    parts = [f"{run.counts[s]} {s}" for s in _ORDER if run.counts.get(s)]
    return BoardRunView(
        id=run.id,
        name=run.name,
        trigger=run.trigger,
        status=run.status,
        age=fmt.age(now - run.created_at),
        tasks=", ".join(parts) or "no tasks",
    )


def _tasks(conn: sqlite3.Connection, runs: Sequence[RunRow]) -> tuple[BoardTaskView, ...]:
    return tuple(
        BoardTaskView(
            run_id=t.run_id,
            key=t.key,
            kind=t.kind,
            status=t.status,
            attempts=f"{t.attempts}/{t.max_attempts}",
            error=t.error if t.status != "done" else "",
        )
        for run in runs
        for t in run_tasks(conn, run.id)
    )


def _breakers(conn: sqlite3.Connection) -> tuple[BreakerView, ...]:
    return tuple(
        BreakerView(
            kind=b.kind,
            state=b.state,
            until=fmt.wib(b.opened_until.astimezone(UTC).isoformat()) if b.opened_until else "-",
        )
        for b in breakers(conn)
        if b.state != "closed"
    )


def _latest_proposal(conn: sqlite3.Connection) -> tuple[str, str, str]:
    row = conn.execute(
        "SELECT run_id, result, finished_at FROM pipeline_tasks"
        " WHERE kind = 'synthesis' AND status = 'done' AND result IS NOT NULL"
        " ORDER BY finished_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return "", "", ""
    text = str(loads(str(row[1])).get("proposal", "")).strip()
    return text[:PROPOSAL_MAX], str(row[0]), fmt.wib(str(row[2]))
