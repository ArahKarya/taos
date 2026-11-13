"""Job bawaan (FR-SCH-04, FR-EVAL-05): laporan harian, evaluasi mingguan, kurator.

Semua job di sini skrip-saja (tanpa LLM). Mode monitor (FR-SCH-03) ada di `scheduler.monitor`
(diekspor ulang di sini). Job membuka koneksi SQLite sendiri di thread job.
"""

import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import date, datetime, timedelta

from taos.autopilot.view import daily_line
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.gateway.digest import build_digest, wib_day
from taos.gateway.notices import Notice, wanted
from taos.gateway.outbox import queue_texts
from taos.journal import db
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job

DAILY_REPORT = "daily-report"
WEEKLY_REPORT = "weekly-report"
WIB_ZONE = "Asia/Jakarta"  # daily_summary_at didefinisikan dalam WIB
REPORT_CHARS = 3400
DAILY_CATCH_UP = timedelta(hours=23)
QUEUE_ATTEMPTS = 3


def _recipients(config: TaosConfig) -> tuple[int, ...]:
    """Operator Telegram yang menerima laporan level `trades`; kosong = job laporan tidak dibuat."""
    telegram = config.gateway.telegram
    if not wanted(Notice("trades", ""), telegram.notify_level):
        return ()
    return telegram.allowed_user_ids


def _queue(paths: ProfilePaths, recipients: tuple[int, ...], text: str) -> None:
    """state.db sibuk sesaat tidak boleh menghilangkan laporan yang sudah dibangun (H2)."""
    for attempt in range(1, QUEUE_ATTEMPTS + 1):
        try:
            queue_texts(paths.state_db, recipients, [text])
            return
        except sqlite3.OperationalError:
            if attempt == QUEUE_ATTEMPTS:
                raise
            time.sleep(attempt)


def daily_report_job(paths: ProfilePaths, config: TaosConfig) -> Job | None:
    recipients = _recipients(config)
    if not recipients:
        return None
    hour, minute = config.gateway.telegram.daily_summary_at.split(":")
    schedule = Schedule.parse(f"{int(minute)} {int(hour)} * * *", timezone=WIB_ZONE)

    def run(slot: datetime) -> str:
        day: date = wib_day(slot) - timedelta(days=1)
        with closing(db.connect(paths.trades_db)) as trades:
            text = build_digest(trades, day, currency=config.base_currency)
        _queue(paths, recipients, _with_autopilot(paths, text, slot))
        return f"summary for {day.isoformat()} queued"

    # Ringkasan tetap dikirim bila daemon baru hidup siang hari (review #84, H2).
    return Job(DAILY_REPORT, schedule, run, catch_up=DAILY_CATCH_UP)


def _with_autopilot(paths: ProfilePaths, text: str, slot: datetime) -> str:
    """A1: baris autopilot (state + aksi 24 jam); gagal baca tidak menahan laporan harian."""
    try:
        with closing(db.open_database(paths.state_db, "state")) as conn:
            line = daily_line(conn, paths.name, slot)
    except sqlite3.Error:
        return text + "\nAutopilot: state unreadable"
    return text if line is None else f"{text}\n{line}"


def weekly_report_job(paths: ProfilePaths, config: TaosConfig) -> Job | None:
    recipients = _recipients(config)
    cron = config.scheduler.weekly_report
    if not recipients or cron is None:
        return None
    schedule = Schedule.parse(cron, timezone=config.scheduler.timezone)

    def run(slot: datetime) -> str:
        from taos.report import ReportError, ReportRequest, build_report, render_report  # noqa: PLC0415 - modul berat (DuckDB)

        request = ReportRequest(paths.name, since=slot - timedelta(days=7), baselines=False)
        try:
            lines = render_report(build_report(request, source=None, now=slot))
        except ReportError as exc:
            lines = [str(exc)]
        text = "\n".join(["📈 Weekly evaluation (last 7 days)", *lines])[:REPORT_CHARS]
        _queue(paths, recipients, text)
        return "weekly evaluation queued"

    return Job(WEEKLY_REPORT, schedule, run)


CURATOR = "strategy-curator"
StatusChange = Callable[[str, str], None]


def curator_job(
    paths: ProfilePaths, config: TaosConfig, on_change: StatusChange | None = None
) -> Job | None:
    """Kurator mingguan (FR-SKL-04, B28). Berjalan walau tanpa Telegram: status strategi tetap
    dijaga; laporan dikirim bila ada operator di level `trades`."""
    cron = config.scheduler.curator
    if cron is None:
        return None
    schedule = Schedule.parse(cron, timezone=config.scheduler.timezone)
    recipients = _recipients(config)

    def run(slot: datetime) -> str:
        from taos.skills.curator import Curator  # noqa: PLC0415 - hindari siklus skills↔scheduler

        result = Curator(paths, config).run(slot, on_change)
        if recipients:
            _queue(paths, recipients, result.report)
        return f"{len(result.changes)} status change(s)"

    return Job(CURATOR, schedule, run)
