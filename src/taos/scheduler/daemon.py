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
from taos.gateway.agent_chat import AGENT_BUSY
from taos.gateway.notices import Notice, wanted
from taos.gateway.outbox import queue_texts
from taos.pipeline.jobs import pipeline_jobs
from taos.runtime import TradingRuntime
from taos.scheduler.jobs import (
    MonitorJob,
    StatusChange,
    curator_job,
    daily_report_job,
    weekly_report_job,
)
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
    on_status_change: StatusChange | None = None,
) -> Scheduler | None:
    try:
        jobs = build_jobs(paths, config, runtime, desk=desk, write=write)
        curator = curator_job(paths, config, on_status_change)
        if curator is not None:
            jobs.append(curator)
        if not jobs:
            return None
        scheduler = Scheduler(paths.state_db, jobs)
    except Exception as exc:
        _log.exception("scheduler could not start")
        write(f"Scheduler off: {type(exc).__name__} (see logs)")
        _alert(paths, config, f"⚠️ Scheduler off: {type(exc).__name__}. Reports and monitors"
               " are not running; trading, stops and the kill switch are unaffected.")  # fmt: skip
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
    jobs.extend(pipeline_jobs(paths, config, write))  # F8 (B49): run baru di papan pipeline
    return jobs


def _waker(
    paths: ProfilePaths, config: TaosConfig, monitor: MonitorConfig, desk: Waker | None
) -> Callable[[str, str], tuple[bool, str]]:
    telegram = config.gateway.telegram
    trades = wanted(Notice("trades", ""), telegram.notify_level)
    notify = telegram.allowed_user_ids if trades else ()

    def wake(summary: str, prompt: str) -> tuple[bool, str]:
        _log.warning("%s", summary)
        if desk is None or not telegram.allowed_user_ids:
            _queue(paths, notify, summary)
            return True, "operator notified (no LLM agent configured)"
        # Satu giliran agent (operator pertama), bukan satu per operator (review #84, M4).
        reason = desk.wake(telegram.allowed_user_ids[0], prompt)
        if reason == AGENT_BUSY:
            return False, "agent busy; retried on the next run"
        _queue(
            paths, notify, summary if reason is None else f"{summary}\nAgent not woken: {reason}"
        )
        return True, f"agent not woken: {reason}" if reason else f"agent woken by {monitor.name}"

    return wake


def _queue(paths: ProfilePaths, recipients: tuple[int, ...], text: str) -> None:
    if recipients:
        queue_texts(paths.state_db, recipients, [text])


def _alert(paths: ProfilePaths, config: TaosConfig, text: str) -> None:
    try:
        _queue(paths, config.gateway.telegram.allowed_user_ids, text)
    except Exception:
        _log.exception("could not queue the scheduler alert")
