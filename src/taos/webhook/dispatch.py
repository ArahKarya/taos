"""Aksi webhook yang sudah terautentikasi (B54). Hanya tiga, semuanya tanpa jalur ke pasar:

- `wake`: satu giliran agent *terbatas* (toolset hanya-baca, tanpa trade) lewat AgentDesk;
- `monitor`: evaluasi segera monitor yang dikonfigurasi (pemicu deterministik yang sama);
- `pipeline`: run baru pipeline terjadwal yang dikonfigurasi (pekerja papan tanpa trade, B49).

Tidak ada aksi yang menyentuh OMS, Risk Engine, kill switch, batas risiko, allowlist, atau
config. Order tetap hanya lahir dari usulan agent di giliran biasa, lewat RiskEngine -> OMS.
"""

import threading
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from http import HTTPStatus

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.pipeline.jobs import enqueue_pipeline
from taos.pipeline.template import TemplateError
from taos.scheduler.daemon import Waker, monitor_waker
from taos.scheduler.monitor import MonitorJob, Wake
from taos.webhook.budget import WebhookBudget
from taos.webhook.protocol import Payload, fence_note, sanitize_note

EnqueuePipeline = Callable[[ProfilePaths, str, str], str | None]
WAKE_BUDGET_USED = "daily webhook wake budget used up"
PIPELINE_BUDGET_USED = "daily webhook pipeline budget used up"
TRIGGER_PREFIX = "webhook:"


@dataclass(frozen=True)
class Outcome:
    status: HTTPStatus
    detail: str


def wake_prompt(note: str | None) -> str:
    lines = [
        "[Automatic wake-up by an authenticated webhook, not typed by the operator]",
        "This turn is read-only: you have no order tools here. Check the market and the open"
        " positions with your tools and reply briefly. If an order seems warranted, say why; it"
        " can only be placed later under the normal rules, through the Risk Engine.",
    ]
    if note is not None:
        lines.append(fence_note(note))
    return "\n".join(lines)


class WebhookDispatcher:
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        paths: ProfilePaths,
        config: TaosConfig,
        *,
        monitors: Mapping[str, MonitorJob],
        desk: Waker | None,
        enqueue: EnqueuePipeline = enqueue_pipeline,
        budget: WebhookBudget | None = None,
    ) -> None:
        self._paths = paths
        self._config = config
        self._monitors = dict(monitors)
        self._desk = desk
        self._enqueue = enqueue
        settings = config.webhook
        self._budget = budget or WebhookBudget(
            paths.state_db,
            wakes_per_day=settings.max_wakes_per_day,
            pipelines_per_day=settings.max_pipeline_runs_per_day,
        )
        pipelines = config.scheduler.pipelines if config.pipeline.enabled else ()
        self._pipelines = frozenset(p.name for p in pipelines)
        self._pipeline_lock = threading.Lock()  # cek "sedang berjalan" + buat run = satu langkah

    def __call__(self, payload: Payload, request_id: str) -> Outcome:
        if payload.action == "wake":
            return self._wake(payload.note)
        if payload.action == "monitor":
            return self._monitor(payload.target or "")
        return self._pipeline(payload.target or "", request_id)

    def _waker(self, name: str) -> Wake:
        """Wake terbatas yang memakan sub-budget webhook; jatah dikembalikan bila agent (atau
        operator) tidak benar-benar dibangunkan."""
        inner = monitor_waker(self._paths, self._config, name, self._desk, restricted=True)

        def wake(summary: str, prompt: str) -> tuple[bool, str]:
            if not self._budget.reserve("wake"):
                return False, WAKE_BUDGET_USED
            consumed, detail = inner(summary, prompt)
            if not consumed:
                self._budget.refund("wake")
            return consumed, detail

        return wake

    def _wake(self, note: str | None) -> Outcome:
        summary = "📨 Webhook wake-up" + (f": {sanitize_note(note)}" if note else "")
        consumed, detail = self._waker("webhook")(summary, wake_prompt(note))
        if consumed:
            return Outcome(HTTPStatus.ACCEPTED, detail)
        if detail == WAKE_BUDGET_USED:
            return Outcome(HTTPStatus.TOO_MANY_REQUESTS, detail)
        return Outcome(HTTPStatus.SERVICE_UNAVAILABLE, f"{detail}; retry later")

    def _monitor(self, name: str) -> Outcome:
        job = self._monitors.get(name)
        if job is None:
            return Outcome(HTTPStatus.NOT_FOUND, "unknown monitor")
        result = job.evaluate(self._waker(name), origin="webhook")
        if WAKE_BUDGET_USED in result:
            return Outcome(HTTPStatus.TOO_MANY_REQUESTS, result)
        delivered = any(mark in result for mark in ("agent woken", "operator notified"))
        if result == "monitor busy" or (result.startswith("threshold crossed") and not delivered):
            return Outcome(HTTPStatus.SERVICE_UNAVAILABLE, result)
        return Outcome(HTTPStatus.ACCEPTED, result)

    def _pipeline(self, name: str, request_id: str) -> Outcome:
        if name not in self._pipelines:
            return Outcome(HTTPStatus.NOT_FOUND, "unknown pipeline")
        with self._pipeline_lock:
            if _webhook_run_active(self._paths, name):
                # Satu run aktif per nama: tanda tangan baru tidak membuat antrian run (M2).
                return Outcome(HTTPStatus.CONFLICT, "a webhook run of this pipeline is running")
            if not self._budget.reserve("pipeline"):
                return Outcome(HTTPStatus.TOO_MANY_REQUESTS, PIPELINE_BUDGET_USED)
            try:
                run_id = self._enqueue(self._paths, name, f"{TRIGGER_PREFIX}{request_id}")
            except TemplateError:
                self._budget.refund("pipeline")
                return Outcome(HTTPStatus.NOT_FOUND, "pipeline template unavailable")
        if run_id is None:
            self._budget.refund("pipeline")
            return Outcome(HTTPStatus.CONFLICT, "run exists")
        return Outcome(HTTPStatus.ACCEPTED, f"run {run_id} queued")


def _webhook_run_active(paths: ProfilePaths, name: str) -> bool:
    with closing(db.connect(paths.state_db)) as conn:
        row = conn.execute(
            "SELECT 1 FROM pipeline_runs WHERE name = ? AND status = 'running'"
            " AND substr(trigger, 1, ?) = ? LIMIT 1",
            (name, len(TRIGGER_PREFIX), TRIGGER_PREFIX),
        ).fetchone()
    return row is not None
