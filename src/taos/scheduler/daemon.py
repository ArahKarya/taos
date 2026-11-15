"""Perakitan scheduler di `taos run` (F4-5): job bawaan + monitor, satu thread penjadwal.

Gagal menyiapkan scheduler tidak menghentikan trading: strategi tetap dijadwalkan oleh runner
(dengan ledger-nya sendiri), stop guardian dan kill switch tetap jalan.
"""

import logging
from collections.abc import Callable
from contextlib import ExitStack
from decimal import Decimal
from typing import Protocol, cast

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.datahub.job import hub_job
from taos.gateway.agent_chat import AGENT_BUSY, RESTRICTED_UNAVAILABLE
from taos.gateway.notices import Notice, wanted
from taos.gateway.outbox import queue_texts
from taos.pipeline.jobs import pipeline_jobs
from taos.runtime import TradingRuntime
from taos.scheduler.jobs import (
    StatusChange,
    curator_job,
    daily_report_job,
    weekly_report_job,
)
from taos.scheduler.monitor import MonitorJob, MonitorSources
from taos.scheduler.service import Job, Scheduler

_log = logging.getLogger("taos.scheduler")


class Waker(Protocol):
    def wake(self, chat: int, prompt: str) -> str | None: ...


class RestrictedWaker(Waker, Protocol):
    """Desk yang juga punya giliran hanya-baca untuk pemicu dari luar (webhook, B54)."""

    def wake_restricted(self, chat: int, prompt: str) -> str | None: ...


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
        hub = hub_job(
            paths, config
        )  # Data Hub: proses anak berprioritas rendah, tak menyentuh trading
        if hub is not None:
            jobs.append(hub.job)
            stack.callback(hub.stop)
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
    sources = monitor_sources(config, runtime)
    for monitor in config.scheduler.monitors:
        unknown = [s for s in monitor.symbols if s not in allowed]
        if unknown:
            # Feed harga hanya berlangganan simbol allowlist; monitor tanpa harga tidak berguna.
            write(f"Monitor {monitor.name} skipped: {', '.join(unknown)} not on the allowlist")
            continue
        if monitor.funding_abs_gte is not None and sources.funding is None:
            # Config sudah menolak funding di spot; ini penjaga kedua bila venue runtime berbeda.
            write(f"Monitor {monitor.name} skipped: funding needs a perp venue")
            continue
        wake = monitor_waker(paths, config, monitor.name, desk)
        jobs.append(MonitorJob(paths, monitor, runtime.market.quote, wake, sources=sources).job)
    jobs.extend(pipeline_jobs(paths, config, write))  # F8 (B49): run baru di papan pipeline
    return jobs


def monitor_sources(config: TaosConfig, runtime: TradingRuntime) -> MonitorSources:
    """Funding hanya untuk venue perps; saldo bebas mata uang dasar dari venue (read-only)."""
    venue = config.venues.get(runtime.venue.name)
    perp = venue is not None and venue.market == "perp"
    currency = config.base_currency

    def free_balance() -> Decimal | None:
        balance = runtime.venue.balances().get(currency)
        return balance.free if balance is not None else None

    funding = runtime.market.funding_rate if perp else None
    return MonitorSources(funding=funding, balance=free_balance, currency=currency)


def monitor_waker(
    paths: ProfilePaths,
    config: TaosConfig,
    name: str,
    desk: Waker | None,
    *,
    restricted: bool = False,
) -> Callable[[str, str], tuple[bool, str]]:
    """Wake bersama monitor terjadwal dan webhook. `restricted` = giliran hanya-baca; desk tanpa
    giliran terbatas tidak pernah dipakai (operator hanya diberi tahu)."""
    telegram = config.gateway.telegram
    trades = wanted(Notice("trades", ""), telegram.notify_level)
    notify = telegram.allowed_user_ids if trades else ()

    told: set[str] = set()  # alasan "tidak dibangunkan" yang sudah diberitahukan (anti-spam)

    def wake(summary: str, prompt: str) -> tuple[bool, str]:
        _log.warning("%s", summary)
        if desk is None or not telegram.allowed_user_ids:
            _queue(paths, notify, summary)
            return True, "operator notified (no LLM agent configured)"
        # Satu giliran agent (operator pertama), bukan satu per operator (review #84, M4).
        reason = _call(desk, telegram.allowed_user_ids[0], prompt, restricted=restricted)
        if reason is None:
            told.clear()
            _queue(paths, notify, summary)
            return True, f"agent woken by {name}"
        if reason == AGENT_BUSY:
            return False, "agent busy; retried on the next run"
        # Agent tidak benar-benar dibangunkan (budget habis, tanpa agent terbatas): pemicu tidak
        # dianggap ditangani, dicoba lagi run berikutnya (review M3); operator diberi tahu sekali.
        if reason not in told:
            told.add(reason)
            _queue(paths, notify, f"{summary}\nAgent not woken: {reason}")
        return False, f"agent not woken: {reason}; retried on the next run"

    return wake


def _call(desk: Waker, chat: int, prompt: str, *, restricted: bool) -> str | None:
    if not restricted:
        return desk.wake(chat, prompt)
    method = getattr(desk, "wake_restricted", None)
    if not callable(method):
        return RESTRICTED_UNAVAILABLE
    return cast("RestrictedWaker", desk).wake_restricted(chat, prompt)


def _queue(paths: ProfilePaths, recipients: tuple[int, ...], text: str) -> None:
    if recipients:
        queue_texts(paths.state_db, recipients, [text])


def _alert(paths: ProfilePaths, config: TaosConfig, text: str) -> None:
    try:
        _queue(paths, config.gateway.telegram.allowed_user_ids, text)
    except Exception:
        _log.exception("could not queue the scheduler alert")
