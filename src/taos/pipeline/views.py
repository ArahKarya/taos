"""Tampilan teks papan untuk CLI dan Telegram `/board` (hanya baca)."""

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from taos.dashboard.readonly import open_readonly
from taos.pipeline.breaker import BreakerState
from taos.pipeline.model import RunRow, TaskRow
from taos.pipeline.queries import breakers, get_run, recent_runs, run_tasks
from taos.pipeline.synthesis import LABEL

TELEGRAM_RUNS = 5
SUMMARY_MAX = 120
EMPTY = "No pipeline runs yet."
_ORDER = ("done", "claimed", "ready", "pending", "failed", "blocked", "cancelled")


def _when(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def run_line(run: RunRow) -> str:
    total = sum(run.counts.values())
    parts = [f"{run.counts[s]} {s}" for s in _ORDER if run.counts.get(s)]
    return (
        f"{run.id} {run.name} · {run.status} · {', '.join(parts) or 'no tasks'} ({total})"
        f" · {_when(run.created_at)}"
    )


def breaker_line(state: BreakerState, now: datetime) -> str:
    if state.state == "open" and state.opened_until is not None and now >= state.opened_until:
        return f"breaker {state.kind}: open, cooldown over (next claim is a probe)"
    until = f" until {_when(state.opened_until)}" if state.opened_until else ""
    extra = until if state.state == "open" else f" ({state.failures} recent failure(s))"
    return f"breaker {state.kind}: {state.state}{extra}"


def render_runs(conn: sqlite3.Connection, limit: int, now: datetime) -> list[str]:
    lines = [run_line(r) for r in recent_runs(conn, limit)] or [EMPTY]
    lines.extend(breaker_line(b, now) for b in breakers(conn) if b.state != "closed")
    return lines


def render_run(conn: sqlite3.Connection, run_id: str) -> list[str] | None:
    run = get_run(conn, run_id)
    if run is None:
        return None
    lines = [run_line(run), f"trigger: {run.trigger}"]
    for task in run_tasks(conn, run_id):
        lines.append(_task_line(task))
        lines.extend(f"    {line}" for line in _result_lines(task))
    return lines


def _task_line(task: TaskRow) -> str:
    after = f" after {','.join(task.after)}" if task.after else ""
    line = f"  {task.key} [{task.kind}] {task.status} {task.attempts}/{task.max_attempts}{after}"
    if task.error and task.status != "done":
        line += f" — {task.error}"
    return line


def _result_lines(task: TaskRow) -> list[str]:
    result = task.result
    if not result or task.status != "done":
        return []
    if "proposal" in result:
        return [f"{LABEL.upper()}:", *str(result["proposal"]).splitlines()]
    if "skipped" in result:
        return [f"skipped: {result['skipped']}"]
    brief = result.get("brief")
    if isinstance(brief, Mapping):
        return [_brief_line(result, cast("Mapping[str, object]", brief))]
    top = result.get("top")
    if isinstance(top, list):
        return [f"top: {', '.join(str(s) for s in cast('list[object]', top))}"]
    return []


def _brief_line(result: Mapping[str, object], brief: Mapping[str, object]) -> str:
    summary = str(brief.get("one_line_summary", ""))[:SUMMARY_MAX]
    return (
        f"{result.get('symbol')} {brief.get('domain')}: {brief.get('bias')}"
        f" score={brief.get('score')} conf={brief.get('confidence')} — {summary}"
    )


def board_summary(state_db: Path, now: datetime | None = None) -> str:
    """Telegram `/board`: run terbaru dan statusnya, plus usulan yang siap.

    Hanya baca sungguhan: koneksi `mode=ro` tanpa migrasi (review F8, LOW); DB yang belum ada
    atau belum dimigrasi berarti belum ada run.
    """
    try:
        conn = open_readonly(state_db)
    except (FileNotFoundError, sqlite3.Error):
        return EMPTY
    with closing(conn):
        try:
            lines = render_runs(conn, TELEGRAM_RUNS, now or datetime.now(UTC))
            ready = conn.execute(
                "SELECT run_id FROM pipeline_tasks WHERE kind = 'synthesis' AND status = 'done'"
                " ORDER BY finished_at DESC LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError:
            return EMPTY  # tabel papan belum ada (daemon belum pernah memigrasi DB ini)
    if ready is not None:
        lines.append(f"Latest proposal ({LABEL}): taos board show {ready[0]}")
    return "\n".join(lines)
