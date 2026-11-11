"""`taos board list|show|cancel|run` (logika CLI; `cli.py` hanya merangkai opsi)."""

from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.journal import db
from taos.pipeline.board import Board
from taos.pipeline.dag import DagError
from taos.pipeline.inline import run_inline
from taos.pipeline.jobs import enqueue_pipeline
from taos.pipeline.template import TemplateError
from taos.pipeline.views import render_run, render_runs

Write = Callable[[str], None]


def _paths(profile: str, write: Write) -> ProfilePaths | None:
    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        write(f"Error: {exc}")
        return None
    if not paths.config.exists():
        write(f"Error: profile '{profile}' not found; create it with: taos init {profile}")
        return None
    return paths


def board_list(profile: str, limit: int, write: Write) -> int:
    paths = _paths(profile, write)
    if paths is None:
        return 1
    with closing(db.open_database(paths.state_db, "state")) as conn:
        for line in render_runs(conn, limit, datetime.now(UTC)):
            write(line)
    return 0


def board_show(profile: str, run_id: str, write: Write) -> int:
    paths = _paths(profile, write)
    if paths is None:
        return 1
    with closing(db.open_database(paths.state_db, "state")) as conn:
        lines = render_run(conn, run_id)
    if lines is None:
        write(f"Error: no pipeline run {run_id!r}; see: taos board list --profile {profile}")
        return 1
    for line in lines:
        write(line)
    return 0


def board_cancel(profile: str, run_id: str, write: Write) -> int:
    paths = _paths(profile, write)
    if paths is None:
        return 1
    board = Board.open(paths.state_db)
    try:
        cancelled = board.cancel(run_id)
    finally:
        board.close()
    if cancelled is None:
        write(f"Error: no pipeline run {run_id!r}")
        return 1
    write(f"Run {run_id}: {cancelled} open task(s) cancelled." if cancelled
          else f"Run {run_id} had no open tasks (already finished or cancelled).")  # fmt: skip
    return 0


def board_run(profile: str, name: str, write: Write, *, inline: bool = False) -> int:
    paths = _paths(profile, write)
    if paths is None:
        return 1
    if inline:
        try:
            config = load_config(paths.config)
        except ConfigError as exc:
            write(f"Error: {exc}")
            return 1
        return run_inline(paths, config, name, write)
    trigger = f"cli:{datetime.now(UTC).isoformat(timespec='microseconds')}"
    try:
        run_id = enqueue_pipeline(paths, name, trigger)
    except (TemplateError, DagError) as exc:
        write(f"Error: {exc}")
        return 1
    if run_id is None:
        write("Error: a run with this trigger already exists; try again")
        return 1
    write(f"Queued pipeline {name} as {run_id}.")
    write("The running daemon (taos run) works through it; LLM tasks wait while the LLM budget"
          " is used up. Output is analysis and a proposal, never an order.")  # fmt: skip
    write(f"Follow it with: taos board show {run_id} --profile {profile}")
    return 0
