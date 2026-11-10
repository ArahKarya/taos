"""Perakitan scheduler di `taos run` (F4-5): job bawaan + monitor, satu thread penjadwal.

Gagal menyiapkan scheduler tidak menghentikan trading: strategi tetap dijadwalkan oleh runner
(dengan ledger-nya sendiri), stop guardian dan kill switch tetap jalan.
"""

import logging
from collections.abc import Callable
from contextlib import ExitStack
from typing import Protocol

from taos.config.profile import ProfilePaths
from taos.config.schema import MonitorConfig, TaosConfig
from taos.gateway.notices import Notice, wanted
from taos.gateway.outbox import queue_texts
from taos.runtime import TradingRuntime
from taos.scheduler.jobs import MonitorJob, daily_report_job, weekly_report_job
from taos.scheduler.service import Job, Scheduler

_log = logging.getLogger("taos.scheduler")


class Waker(Protocol):
    def wake(self, chat: int, prompt: str) -> str | None: ...


def serve_scheduler(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    *,
    write: Callable[[str], None],
    desk: Waker | None,
) -> Scheduler | None:
    jobs = build_jobs(paths, config, runtime, desk=desk, write=write)
    if not jobs:
        return None
    try:
        scheduler = Scheduler(paths.state_db, jobs)
    except Exception as exc:
        _log.exception("scheduler could not start")
        write(f"Scheduler off: {type(exc).__name__} (see logs)")
        return None
    scheduler.start()
    stack.callback(scheduler.close)
    write("Scheduled jobs: " + ", ".join(f"{j.name} ({j.schedule.text})" for j in jobs))
    return scheduler


def build_jobs(
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    *,
    desk: Waker | None,
    write: Callable[[str], None],
) -> list[Job]:
    jobs = [j for j in (daily_report_job(paths, config), weekly_report_job(paths, config)) if j]
    allowed = set(config.risk.allowlist.get(runtime.venue.name, ()))
    for monitor in config.scheduler.monitors:
        unknown = [s for s in monitor.symbols if s not in allowed]
        if unknown:
            # Feed harga hanya berlangganan simbol allowlist; monitor tanpa harga tidak berguna.
            write(f"Monitor {monitor.name} skipped: {', '.join(unknown)} not on the allowlist")
            continue
        wake = _waker(paths, config, monitor, desk)
        jobs.append(MonitorJob(paths, monitor, runtime.market.quote, wake).job)
    return jobs


def _waker(
    paths: ProfilePaths, config: TaosConfig, monitor: MonitorConfig, desk: Waker | None
) -> Callable[[str, str], str]:
    telegram = config.gateway.telegram
    notify = (
        telegram.allowed_user_ids if wanted(Notice("trades", ""), telegram.notify_level) else ()
    )

    def wake(summary: str, prompt: str) -> str:
        _log.warning("%s", summary)
        if notify:
            queue_texts(paths.state_db, notify, [summary])
        if desk is None or not telegram.allowed_user_ids:
            return "operator notified (no LLM agent configured)"
        reasons = [desk.wake(chat, prompt) for chat in telegram.allowed_user_ids]
        failed = [r for r in reasons if r]
        if failed:
            return f"agent not woken: {failed[0]}"
        return f"agent woken by {monitor.name}"

    return wake
