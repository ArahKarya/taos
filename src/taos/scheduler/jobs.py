"""Job bawaan (FR-SCH-03/04, FR-EVAL-05): laporan harian, evaluasi mingguan, mode monitor.

Semua job di sini skrip-saja (tanpa LLM), kecuali monitor yang *bisa* membangunkan agent lewat
callable `wake` dari daemon. Job membuka koneksi SQLite sendiri di thread job.
"""

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import cast

from taos.config.profile import ProfilePaths
from taos.config.schema import MonitorConfig, TaosConfig
from taos.domain.types import PriceQuote
from taos.gateway.digest import build_digest, wib_day
from taos.gateway.notices import Notice, wanted
from taos.gateway.outbox import queue_texts
from taos.journal import db
from taos.journal.db import transaction
from taos.journal.decimal_codec import from_db
from taos.oms.periodic import utcnow
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job

DAILY_REPORT = "daily-report"
WEEKLY_REPORT = "weekly-report"
WIB_ZONE = "Asia/Jakarta"  # daily_summary_at didefinisikan dalam WIB
REPORT_CHARS = 3400
DAILY_CATCH_UP = timedelta(hours=23)
QUEUE_ATTEMPTS = 3
_HUNDRED = Decimal(100)

Quote = Callable[[str], PriceQuote | None]
# (ringkasan untuk operator, prompt agent) -> (pemicu sudah ditangani?, keterangan)
Wake = Callable[[str, str], tuple[bool, str]]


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
        _queue(paths, recipients, text)
        return f"summary for {day.isoformat()} queued"

    # Ringkasan tetap dikirim bila daemon baru hidup siang hari (review #84, H2).
    return Job(DAILY_REPORT, schedule, run, catch_up=DAILY_CATCH_UP)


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

        result = Curator(paths, config).run(slot)
        if on_change is not None:
            for name, status in result.changes:
                on_change(name, status)
        if recipients:
            _queue(paths, recipients, result.report)
        return f"{len(result.changes)} status change(s)"

    return Job(CURATOR, schedule, run)


# --- mode monitor (FR-SCH-03) -------------------------------------------------------------


class MonitorJob:
    """Ambil harga (feed lokal, tanpa jaringan tambahan) dan posisi, hash, bandingkan baseline.

    Baseline = data saat agent terakhir dibangunkan. Agent dibangunkan hanya bila harga bergerak
    ≥ `move_pct` dari baseline; diff dimasukkan ke prompt agar agent tidak perlu menebak.
    """

    def __init__(
        self, paths: ProfilePaths, monitor: MonitorConfig, quote: Quote, wake: Wake
    ) -> None:
        self._paths = paths
        self._monitor = monitor
        self._quote = quote
        self._wake = wake

    @property
    def job(self) -> Job:
        return Job(f"monitor-{self._monitor.name}", Schedule.parse(self._monitor.every), self)

    def __call__(self, _slot: datetime) -> str:
        current = self._prices()
        if not current:
            return "no fresh quotes"
        positions = self._positions()
        with closing(db.open_database(self._paths.state_db, "state")) as state:
            previous = _load_state(state, self._monitor.name)
            baseline = previous[1] if previous is not None else None
            # Simbol tanpa quote sesaat tetap memakai harga baseline lamanya (review #84, M2).
            prices = {**_baseline_prices(baseline), **current}
            data: dict[str, object] = {"prices": prices, "positions": positions}
            digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
            if previous is not None and previous[0] == digest:
                return "unchanged"
            moves = _moves(baseline, current, self._monitor.move_pct)
            if baseline is None or not moves:
                _save_state(state, self._monitor.name, digest, baseline or data)
                return "baseline recorded" if baseline is None else "changed below threshold"
        summary, prompt = self._texts(moves, positions)
        consumed, detail = self._wake(summary, prompt)
        if consumed:
            # Baseline maju hanya setelah pemicu ditangani; agent sibuk = dicoba run berikutnya
            # (review #84, M1).
            with closing(db.open_database(self._paths.state_db, "state")) as state:
                _save_state(state, self._monitor.name, digest, data)
        return f"threshold crossed: {detail}"

    def _prices(self) -> dict[str, str]:
        prices: dict[str, str] = {}
        for symbol in self._monitor.symbols:
            quote = self._quote(symbol)
            if quote is not None and quote.bid > 0:  # harga nol/negatif tidak pernah jadi baseline
                prices[symbol] = _plain((quote.bid + quote.ask) / 2)
        return prices

    def _positions(self) -> dict[str, str]:
        with closing(db.connect(self._paths.trades_db)) as trades:
            rows = trades.execute("SELECT symbol, qty FROM positions").fetchall()
        totals: dict[str, Decimal] = {}
        for symbol, qty in rows:
            totals[str(symbol)] = totals.get(str(symbol), Decimal(0)) + from_db(qty)
        return {s: _plain(q) for s, q in sorted(totals.items()) if q != 0}

    def _texts(self, moves: list[str], positions: dict[str, str]) -> tuple[str, str]:
        name, pct = self._monitor.name, self._monitor.move_pct
        held = ", ".join(f"{s} {q}" for s, q in positions.items()) or "none"
        summary = f"🔔 Monitor {name}: " + "; ".join(moves) + f" (threshold {pct}%)"
        prompt = "\n".join([
            f"[Automatic wake-up by monitor '{name}', not typed by the operator]",
            f"Price moves since the last wake-up crossed the {pct}% threshold:",
            *(f"- {m}" for m in moves),
            f"Open positions: {held}",
            "Reassess the open positions and plans with your tools. Reply briefly. Propose an"
            " order only if it is clearly needed; every order still goes through the Risk Engine.",
        ])  # fmt: skip
        return summary, prompt


def _baseline_prices(baseline: dict[str, object] | None) -> dict[str, str]:
    raw = baseline.get("prices") if baseline is not None else None
    items = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
    return {k: v for k, v in items.items() if isinstance(v, str)}


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _moves(baseline: dict[str, object] | None, prices: dict[str, str], pct: Decimal) -> list[str]:
    if baseline is None:
        return []
    before = baseline.get("prices")
    old = cast("dict[str, object]", before) if isinstance(before, dict) else {}
    moves: list[str] = []
    for symbol, now_text in prices.items():
        then = old.get(symbol)
        if not isinstance(then, str):
            continue
        start, now = Decimal(then), Decimal(now_text)
        if start <= 0:  # baseline rusak dari versi lama: jangan bagi nol (M3)
            continue
        change = (now - start) / start * _HUNDRED
        if abs(change) >= pct:
            moves.append(f"{symbol} {start} → {now} ({change:+.2f}%)")
    return moves


def _load_state(conn: sqlite3.Connection, name: str) -> tuple[str, dict[str, object]] | None:
    row = conn.execute(
        "SELECT data_hash, baseline_json FROM monitor_state WHERE name = ?", (name,)
    ).fetchone()
    if row is None:
        return None
    baseline: object = json.loads(str(row[1]))
    return str(row[0]), baseline if isinstance(baseline, dict) else {}  # type: ignore[return-value]


def _save_state(
    conn: sqlite3.Connection, name: str, digest: str, baseline: dict[str, object]
) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO monitor_state (name, data_hash, baseline_json, updated_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET data_hash = excluded.data_hash,"
            " baseline_json = excluded.baseline_json, updated_at = excluded.updated_at",
            (name, digest, json.dumps(baseline, sort_keys=True), utcnow().isoformat()),
        )
