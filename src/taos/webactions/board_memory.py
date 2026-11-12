"""Run pipeline dan keputusan usulan memori dari web: jalur yang sama dengan CLI/Telegram.

- Pipeline: `enqueue_pipeline` (sama dengan `taos board run` dan webhook), hanya pipeline yang
  DIJADWALKAN di config (`scheduler.pipelines`, `pipeline.enabled`), pemicu `web:<action_id>`
  (satu run per aksi), dan ditolak bila run pipeline itu masih berjalan (dedupe seperti
  webhook). Budget LLM papan berlaku saat tugas dikerjakan, sama seperti run lain.
- Memori: `MemoryStore.accept(id, check)` / `reject(id)` — kode cek isi yang sama dengan
  `/memory accept <id> <kode>`: operator menerima teks yang ia lihat.
"""

import sqlite3
import threading
from contextlib import closing

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.memory.store import MemoryError, MemoryStore
from taos.pipeline.dag import DagError
from taos.pipeline.jobs import enqueue_pipeline
from taos.pipeline.template import TemplateError
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome

WEB_TRIGGER = "web"


class BoardMemoryActions:
    def __init__(self, paths: ProfilePaths, config: TaosConfig) -> None:
        self._paths = paths
        self._config = config
        self._lock = threading.Lock()  # cek "sedang berjalan" + buat run = satu langkah

    def executors(self) -> dict[str, Executor]:
        return {
            "pipeline-run": self.pipeline_run,
            "memory-accept": self.memory_accept,
            "memory-reject": self.memory_reject,
        }

    def pipeline_run(self, params: dict[str, object], ctx: Context) -> Outcome:
        name = str(params["pipeline"])
        if not self._config.pipeline.enabled:
            raise Refused("pipeline_disabled", "pipeline.enabled is false in this profile")
        if name not in {p.name for p in self._config.scheduler.pipelines}:
            raise Refused("unknown_pipeline", f"pipeline {name} is not configured")
        with self._lock:
            if self._running(name):
                raise Refused("pipeline_running", f"a run of {name} is still running")
            try:
                run_id = enqueue_pipeline(self._paths, name, f"{WEB_TRIGGER}:{ctx.action_id}")
            except (TemplateError, DagError) as exc:
                raise Refused("template_error", str(exc)) from None
        if run_id is None:  # pragma: no cover - pemicu unik per action_id
            raise Refused("pipeline_running", "a run with this trigger already exists")
        return Outcome("accepted", "queued", {"run_id": run_id})

    def _running(self, name: str) -> bool:
        try:
            with closing(db.open_database(self._paths.state_db, "state")) as conn:
                row = conn.execute(
                    "SELECT 1 FROM pipeline_runs WHERE name = ? AND status = 'running' LIMIT 1",
                    (name,),
                ).fetchone()
        except sqlite3.Error:
            return True  # tidak bisa memastikan: tolak (fail closed)
        return row is not None

    def memory_accept(self, params: dict[str, object], _ctx: Context) -> Outcome:
        proposal = int(str(params["proposal_id"]))
        return self._decide(proposal, str(params["check"]), "accepted")

    def memory_reject(self, params: dict[str, object], _ctx: Context) -> Outcome:
        return self._decide(int(str(params["proposal_id"])), None, "rejected")

    def _decide(self, proposal: int, check: str | None, code: str) -> Outcome:
        store = MemoryStore.open(self._paths.state_db)
        try:
            if check is None:
                store.reject(proposal)
            else:
                store.accept(proposal, check)
        except MemoryError as exc:
            text = str(exc)
            reason = "check_mismatch" if "check code" in text else "proposal_not_pending"
            raise Refused(reason, text) from None
        finally:
            store.close()
        return Outcome("done", code, {"proposal_id": proposal})
