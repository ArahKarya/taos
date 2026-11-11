"""Aksi webhook yang sudah terautentikasi (B54). Hanya tiga, semuanya tanpa jalur ke pasar:

- `wake`: satu giliran agent *terbatas* (toolset hanya-baca, tanpa trade) lewat AgentDesk;
- `monitor`: evaluasi segera monitor yang dikonfigurasi (pemicu deterministik yang sama);
- `pipeline`: run baru pipeline terjadwal yang dikonfigurasi (pekerja papan tanpa trade, B49).

Tidak ada aksi yang menyentuh OMS, Risk Engine, kill switch, batas risiko, allowlist, atau
config. Order tetap hanya lahir dari usulan agent di giliran biasa, lewat RiskEngine -> OMS.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.pipeline.jobs import enqueue_pipeline
from taos.pipeline.template import TemplateError
from taos.scheduler.daemon import Waker, monitor_waker
from taos.scheduler.monitor import MonitorJob
from taos.webhook.protocol import Payload, fence_note, sanitize_note

EnqueuePipeline = Callable[[ProfilePaths, str, str], str | None]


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
    def __init__(
        self,
        paths: ProfilePaths,
        config: TaosConfig,
        *,
        monitors: Mapping[str, MonitorJob],
        desk: Waker | None,
        enqueue: EnqueuePipeline = enqueue_pipeline,
    ) -> None:
        self._paths = paths
        self._config = config
        self._monitors = dict(monitors)
        self._desk = desk
        self._enqueue = enqueue
        pipelines = config.scheduler.pipelines if config.pipeline.enabled else ()
        self._pipelines = frozenset(p.name for p in pipelines)

    def __call__(self, payload: Payload, request_id: str) -> Outcome:
        if payload.action == "wake":
            return self._wake(payload.note)
        if payload.action == "monitor":
            return self._monitor(payload.target or "")
        return self._pipeline(payload.target or "", request_id)

    def _waker(self, name: str) -> Callable[[str, str], tuple[bool, str]]:
        return monitor_waker(self._paths, self._config, name, self._desk, restricted=True)

    def _wake(self, note: str | None) -> Outcome:
        summary = "📨 Webhook wake-up" + (f": {sanitize_note(note)}" if note else "")
        consumed, detail = self._waker("webhook")(summary, wake_prompt(note))
        if not consumed:
            return Outcome(HTTPStatus.SERVICE_UNAVAILABLE, "agent busy; retry later")
        return Outcome(HTTPStatus.ACCEPTED, detail)

    def _monitor(self, name: str) -> Outcome:
        job = self._monitors.get(name)
        if job is None:
            return Outcome(HTTPStatus.NOT_FOUND, "unknown monitor")
        result = job.evaluate(self._waker(name), origin="webhook")
        if result == "monitor busy" or "agent busy" in result:
            return Outcome(HTTPStatus.SERVICE_UNAVAILABLE, result)
        return Outcome(HTTPStatus.ACCEPTED, result)

    def _pipeline(self, name: str, request_id: str) -> Outcome:
        if name not in self._pipelines:
            return Outcome(HTTPStatus.NOT_FOUND, "unknown pipeline")
        try:
            run_id = self._enqueue(self._paths, name, f"webhook:{request_id}")
        except TemplateError:
            return Outcome(HTTPStatus.NOT_FOUND, "pipeline template unavailable")
        return Outcome(HTTPStatus.ACCEPTED, f"run {run_id} queued" if run_id else "run exists")
