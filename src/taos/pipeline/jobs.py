"""Pipeline terjadwal (`scheduler.pipelines`): job scheduler yang menaruh run baru di papan.

Job hanya membuat run (cepat, tanpa LLM); pekerjaannya dilakukan `BoardRunner`. Pemicu
`schedule:<slot>` UNIQUE per pipeline, sehingga slot yang sama tidak pernah menghasilkan dua run.
Template dibaca ulang setiap slot: perubahan file berlaku tanpa restart.
"""

from collections.abc import Callable
from datetime import datetime

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.pipeline.board import Board
from taos.pipeline.template import TemplateError, expand, load_template
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job

PREFIX = "pipeline-"


def enqueue_pipeline(paths: ProfilePaths, name: str, trigger: str) -> str | None:
    """ID run baru (None bila pemicu ini sudah pernah membuat run)."""
    specs = expand(load_template(paths.root, name))
    board = Board.open(paths.state_db)
    try:
        return board.create_run(name, specs, trigger=trigger)
    finally:
        board.close()


def pipeline_jobs(
    paths: ProfilePaths, config: TaosConfig, write: Callable[[str], None]
) -> list[Job]:
    if not config.pipeline.enabled:
        if config.scheduler.pipelines:
            write("Scheduled pipelines skipped: pipeline.enabled is false")
        return []
    jobs: list[Job] = []
    for entry in config.scheduler.pipelines:
        try:
            load_template(paths.root, entry.name)
        except TemplateError as exc:
            write(f"Pipeline {entry.name} not scheduled: {exc}")
            continue
        schedule = Schedule.parse(entry.schedule, timezone=config.scheduler.timezone)
        jobs.append(Job(f"{PREFIX}{entry.name}", schedule, _runner(paths, entry.name)))
    return jobs


def _runner(paths: ProfilePaths, name: str) -> Callable[[datetime], str]:
    def run(slot: datetime) -> str:
        run_id = enqueue_pipeline(paths, name, f"schedule:{slot.isoformat()}")
        return f"run {run_id} queued" if run_id else "run for this slot already exists"

    return run
