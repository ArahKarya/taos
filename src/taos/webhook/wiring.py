"""Perakitan webhook masuk di `taos run` (B54). Mati secara default (`webhook.enabled: false`).

Rahasia hilang/lemah atau port sibuk = webhook mati dengan pesan jelas; trading tidak pernah
bergantung pada webhook. Monitor yang bisa dipicu = monitor yang benar-benar dijadwalkan.
"""

import logging
import threading
from collections.abc import Callable
from contextlib import ExitStack
from http.server import ThreadingHTTPServer

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import SecretsError, load_secrets
from taos.scheduler.daemon import Waker
from taos.scheduler.monitor import MonitorJob
from taos.scheduler.service import Scheduler
from taos.webhook.dispatch import WebhookDispatcher
from taos.webhook.protocol import PATH, secret_problem
from taos.webhook.server import WebhookApp, make_webhook_server

_log = logging.getLogger("taos.webhook")
GENERATE_HINT = "generate one with: openssl rand -hex 32"


def webhook_secret(paths: ProfilePaths) -> tuple[str | None, str]:
    """(`WEBHOOK_SECRET` bila ada dan cukup kuat, alasan penolakan tanpa isi rahasia)."""
    try:
        secret = load_secrets(paths.env).get("WEBHOOK_SECRET")
    except (SecretsError, KeyError):
        return None, f"WEBHOOK_SECRET missing in {paths.env}"
    problem = secret_problem(secret)
    return (None, problem) if problem is not None else (secret, "")


def serve_webhook(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    stack: ExitStack,
    *,
    scheduler: Scheduler | None,
    desk: Waker | None,
    write: Callable[[str], None],
) -> ThreadingHTTPServer | None:
    settings = config.webhook
    if not settings.enabled:
        return None
    secret, problem = webhook_secret(paths)
    if secret is None:
        write(f"Webhook off: {problem}; {GENERATE_HINT}")
        return None
    jobs = scheduler.jobs if scheduler is not None else ()
    monitors = {job.run.name: job.run for job in jobs if isinstance(job.run, MonitorJob)}
    dispatcher = WebhookDispatcher(paths, config, monitors=monitors, desk=desk)
    try:
        server = make_webhook_server(
            WebhookApp.build(secret, settings, dispatcher), settings.bind, settings.port
        )
    except OSError as exc:
        _log.warning("webhook could not bind: %s", exc)
        write(f"Webhook off: cannot listen on {settings.bind}:{settings.port} ({exc.strerror})")
        return None
    thread = threading.Thread(target=server.serve_forever, name="taos-webhook", daemon=True)
    thread.start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)  # LIFO: berhenti melayani dulu, lalu socket ditutup
    write(f"Webhook on: POST http://{settings.bind}:{settings.port}{PATH}"
          " (wake/monitor/pipeline only; it can never place orders)")  # fmt: skip
    return server
