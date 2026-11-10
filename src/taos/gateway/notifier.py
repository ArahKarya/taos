"""Notifier FR-GW-05 (F4-4, #70): journal → notice → filter notify_level → antrian outbox.

Berjalan di thread sendiri dengan koneksi SQLite sendiri (WAL: pembaca tidak menahan penulis),
jadi tidak memegang `oms.lock` (kecuali pemeriksaan budget LLM yang singkat, sekali per menit)
dan tidak bisa memperlambat jalur trading.

Setiap tahap (satu tabel journal, data basi, budget, ringkasan) menulis antrian outbox, kursor
rowid, dan penanda harian dalam **satu transaksi state.db**: tahap yang gagal di-rollback dan
dicoba lagi tick berikutnya, tanpa menghilangkan notice tahap lain (review #81, H1/M6). Start
pertama mulai dari baris terakhir, jadi riwayat lama tidak dibanjirkan ke operator.
"""

import logging
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from taos.config.profile import ProfilePaths
from taos.config.schema import NotifyLevel, TaosConfig
from taos.gateway.digest import build_digest, wib_day
from taos.gateway.health import STALE_AFTER, ReconciliationWatch
from taos.gateway.notices import SOURCES, Notice, Source, max_rowid, read_new, wanted
from taos.gateway.outbox import enqueue, transaction
from taos.journal import db
from taos.oms.journal import WIB
from taos.oms.periodic import Periodic, utcnow

_log = logging.getLogger("taos.gateway")
INTERVAL_S = 2
BUDGET_CHECK = timedelta(minutes=1)
ERROR_LOG_EVERY_S = 300  # tahap yang terus gagal tidak boleh membanjiri log tiap 2 detik
RECONCILIATIONS = "reconciliations"


@dataclass
class _Stage:
    """Hasil satu tahap: notice plus penulisan state yang ikut transaksi antrian."""

    notices: list[Notice] = field(default_factory=list[Notice])
    cursors: dict[str, int] = field(default_factory=dict[str, int])
    daily: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])


class Notifier(Periodic):
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        paths: ProfilePaths,
        config: TaosConfig,
        *,
        venues: tuple[str, ...] | None = None,
        budget: Callable[[], str | None] | None = None,
        clock: Callable[[], datetime] = utcnow,
        interval_s: int = INTERVAL_S,
    ) -> None:
        super().__init__("taos-notifier", interval_s=interval_s, clock=clock)
        telegram = config.gateway.telegram
        self._level: NotifyLevel = telegram.notify_level
        self._recipients = telegram.allowed_user_ids
        self._summary_at = time.fromisoformat(telegram.daily_summary_at)
        self._currency = config.base_currency
        self._budget = budget
        self._budget_checked: datetime | None = None
        self._started = clock()
        self._recon = ReconciliationWatch(venues)
        self._errors: dict[str, float] = {}
        # Hanya thread notifier yang memakai kedua koneksi ini setelah konstruksi.
        self._trades = db.connect(paths.trades_db, check_same_thread=False)
        self._state = db.open_database(paths.state_db, "state", check_same_thread=False)
        fresh = self._state.execute("SELECT COUNT(*) FROM notify_cursors").fetchone()[0] == 0
        self._cursors = self._load_cursors()
        if fresh:
            self._skip_past_digest(self._started)

    def close(self) -> None:
        self.stop()
        if self.alive():
            return  # thread masih memakai koneksi; daemon thread selesai bersama proses
        self._trades.close()
        self._state.close()

    def tick(self) -> None:
        if not self._due():
            return
        now = self._clock()
        stages: list[tuple[str, Callable[[], _Stage]]] = [
            *((s.name, lambda s=s: self._source(s)) for s in SOURCES),
            (RECONCILIATIONS, self._reconciliations),
            ("stale", lambda: self._stale(now)),
            ("llm_budget", lambda: self._budget_notice(now)),
            ("daily_summary", lambda: self._digest(now)),
        ]
        for name, run in stages:
            # Status kesehatan di memori ikut dikembalikan bila tahap gagal (review #81 r2, M1).
            saved = self._recon.snapshot()
            try:
                self._commit(run(), now)
            except Exception:  # satu tahap rusak tidak boleh menghentikan tahap lain
                self._recon.restore(saved)
                self._log_failure(name)

    def _commit(self, stage: _Stage, now: datetime) -> None:
        texts = [n.text for n in stage.notices if wanted(n, self._level)]
        if not texts and not stage.cursors and not stage.daily:
            return
        with transaction(self._state):
            enqueue(self._state, self._recipients, texts)
            for name, rowid in stage.cursors.items():
                self._save_cursor(name, rowid)
            for kind, day in stage.daily:
                self._state.execute(
                    "INSERT OR IGNORE INTO notify_daily (kind, day, sent_at) VALUES (?, ?, ?)",
                    (kind, day, now.isoformat()),
                )
        self._cursors.update(stage.cursors)  # hanya setelah commit berhasil

    def _log_failure(self, name: str) -> None:
        now = _time.monotonic()
        if now - self._errors.get(name, -ERROR_LOG_EVERY_S) >= ERROR_LOG_EVERY_S:
            self._errors[name] = now
            _log.exception("notifier stage %s failed; retrying", name)

    # --- tahap journal ---------------------------------------------------------------------

    def _source(self, source: Source) -> _Stage:
        notices, last = read_new(self._trades, source, self._cursors[source.name])
        cursors = {source.name: last} if last != self._cursors[source.name] else {}
        return _Stage(notices, cursors)

    def _reconciliations(self) -> _Stage:
        notices, last = self._recon.read(self._trades, self._cursors[RECONCILIATIONS])
        cursors = {RECONCILIATIONS: last} if last != self._cursors[RECONCILIATIONS] else {}
        return _Stage(notices, cursors)

    def _stale(self, now: datetime) -> _Stage:
        # Masa tenggang setelah start: loop rekonsiliasi belum sempat menulis hasil baru (M5).
        if now - self._started < STALE_AFTER:
            return _Stage()
        return _Stage(self._recon.stale(self._trades, now))

    # --- kursor --------------------------------------------------------------------------

    def _load_cursors(self) -> dict[str, int]:
        saved = dict(self._state.execute("SELECT source, last_rowid FROM notify_cursors"))
        tables = {s.name: s.table for s in SOURCES} | {RECONCILIATIONS: RECONCILIATIONS}
        cursors: dict[str, int] = {}
        with transaction(self._state):
            for name, table in tables.items():
                latest = max_rowid(self._trades, table)
                cursor = int(saved.get(name, latest))
                # DB journal dipulihkan/dibuat ulang (rowid lebih kecil): mulai lagi dari akhir.
                cursors[name] = latest if cursor > latest else cursor
                self._save_cursor(name, cursors[name])
        return cursors

    def _save_cursor(self, name: str, rowid: int) -> None:
        self._state.execute(
            "INSERT INTO notify_cursors (source, last_rowid) VALUES (?, ?)"
            " ON CONFLICT (source) DO UPDATE SET last_rowid = excluded.last_rowid",
            (name, rowid),
        )

    # --- sekali per hari -------------------------------------------------------------------

    def _sent(self, kind: str, day: str) -> bool:
        row = self._state.execute(
            "SELECT 1 FROM notify_daily WHERE kind = ? AND day = ?", (kind, day)
        ).fetchone()
        return row is not None

    def _budget_notice(self, now: datetime) -> _Stage:
        if self._budget is None:
            return _Stage()
        if self._budget_checked is not None and now - self._budget_checked < BUDGET_CHECK:
            return _Stage()
        self._budget_checked = now
        day = wib_day(now).isoformat()
        if self._sent("llm_budget", day):
            return _Stage()
        reason = self._budget()
        if reason is None:
            return _Stage()
        text = f"💸 {reason}. Agents stay asleep until tomorrow (WIB)."
        return _Stage([Notice("errors", text)], daily=[("llm_budget", day)])

    def _digest(self, now: datetime) -> _Stage:
        local = now + WIB
        if local.time() < self._summary_at or not wanted(Notice("trades", ""), self._level):
            return _Stage()
        day = (wib_day(now) - timedelta(days=1)).isoformat()
        if self._sent("daily_summary", day):
            return _Stage()
        text = build_digest(self._trades, date.fromisoformat(day), currency=self._currency)
        return _Stage([Notice("trades", text)], daily=[("daily_summary", day)])

    def _skip_past_digest(self, now: datetime) -> None:
        """Start pertama setelah jam kirim: ringkasan kemarin (sebelum TAOS memantau) dilewati."""
        if (now + WIB).time() >= self._summary_at:
            day = (wib_day(now) - timedelta(days=1)).isoformat()
            self._commit(_Stage(daily=[("daily_summary", day)]), now)
