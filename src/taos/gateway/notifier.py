"""Notifier FR-GW-05 (F4-4, #70): journal → notice → filter notify_level → outbox.

Berjalan di thread sendiri dengan koneksi SQLite sendiri (WAL: pembaca tidak menahan penulis),
jadi tidak memegang `oms.lock` (kecuali pemeriksaan budget LLM yang singkat, sekali per menit)
dan tidak bisa memperlambat jalur trading. Kursor rowid per
tabel disimpan di state.db: restart tidak mengirim ulang dan tidak melewatkan event. Start
pertama mulai dari baris terakhir, jadi riwayat lama tidak dibanjirkan ke operator.
"""

import logging
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Protocol

from taos.config.profile import ProfilePaths
from taos.config.schema import NotifyLevel, TaosConfig
from taos.gateway.digest import build_digest, wib_day
from taos.gateway.health import ReconciliationWatch
from taos.gateway.notices import SOURCES, Notice, max_rowid, read_new, wanted
from taos.journal import db
from taos.oms.journal import WIB
from taos.oms.periodic import Periodic, utcnow

_log = logging.getLogger("taos.gateway")
INTERVAL_S = 2
BUDGET_CHECK = timedelta(minutes=1)
RECONCILIATIONS = "reconciliations"


class NoticeSink(Protocol):
    def put(self, text: str) -> None: ...


class Notifier(Periodic):
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        paths: ProfilePaths,
        config: TaosConfig,
        sink: NoticeSink,
        *,
        budget: Callable[[], str | None] | None = None,
        clock: Callable[[], datetime] = utcnow,
        interval_s: int = INTERVAL_S,
    ) -> None:
        super().__init__("taos-notifier", interval_s=interval_s, clock=clock)
        telegram = config.gateway.telegram
        self._level: NotifyLevel = telegram.notify_level
        self._summary_at = time.fromisoformat(telegram.daily_summary_at)
        self._currency = config.base_currency
        self._sink = sink
        self._budget = budget
        self._budget_checked: datetime | None = None
        self._recon = ReconciliationWatch()
        # Hanya thread notifier yang memakai kedua koneksi ini setelah konstruksi.
        self._trades = db.connect(paths.trades_db, check_same_thread=False)
        self._state = db.open_database(paths.state_db, "state", check_same_thread=False)
        fresh = self._state.execute("SELECT COUNT(*) FROM notify_cursors").fetchone()[0] == 0
        self._cursors = self._load_cursors()
        if fresh:
            self._skip_past_digest(clock())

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
        notices: list[Notice] = []
        for source in SOURCES:
            notices.extend(
                self._read(source.name, lambda c, s=source: read_new(self._trades, s, c))
            )
        notices.extend(self._read(RECONCILIATIONS, lambda c: self._recon.read(self._trades, c)))
        notices.extend(self._recon.stale(self._trades, now))
        notices.extend(self._budget_notice(now))
        notices.extend(self._digest(now))
        for notice in notices:
            if wanted(notice, self._level):
                self._sink.put(notice.text)

    # --- kursor --------------------------------------------------------------------------

    def _load_cursors(self) -> dict[str, int]:
        saved = dict(self._state.execute("SELECT source, last_rowid FROM notify_cursors"))
        cursors: dict[str, int] = {}
        for name in (*(s.name for s in SOURCES), RECONCILIATIONS):
            table = next((s.table for s in SOURCES if s.name == name), RECONCILIATIONS)
            if name in saved:
                cursors[name] = int(saved[name])
            else:
                cursors[name] = max_rowid(self._trades, table)
                self._save_cursor(name, cursors[name])
        return cursors

    def _read(self, name: str, reader: Callable[[int], tuple[list[Notice], int]]) -> list[Notice]:
        try:
            notices, last = reader(self._cursors[name])
        except sqlite3.Error:
            # Journal sedang dimigrasi/terkunci: coba lagi di tick berikutnya, kursor tetap.
            _log.exception("notifier could not read %s", name)
            return []
        if last != self._cursors[name]:
            self._cursors[name] = last
            self._save_cursor(name, last)
        return notices

    def _save_cursor(self, name: str, rowid: int) -> None:
        self._state.execute(
            "INSERT INTO notify_cursors (source, last_rowid) VALUES (?, ?)"
            " ON CONFLICT (source) DO UPDATE SET last_rowid = excluded.last_rowid",
            (name, rowid),
        )

    # --- sekali per hari -------------------------------------------------------------------

    def _once_per_day(self, kind: str, day: str, now: datetime) -> bool:
        """True bila `kind` belum tercatat untuk `day` (dan mencatatnya sekarang)."""
        cursor = self._state.execute(
            "INSERT OR IGNORE INTO notify_daily (kind, day, sent_at) VALUES (?, ?, ?)",
            (kind, day, now.isoformat()),
        )
        return cursor.rowcount == 1

    def _budget_notice(self, now: datetime) -> list[Notice]:
        if self._budget is None:
            return []
        if self._budget_checked is not None and now - self._budget_checked < BUDGET_CHECK:
            return []
        self._budget_checked = now
        reason = self._budget()
        if reason is None or not self._once_per_day("llm_budget", wib_day(now).isoformat(), now):
            return []
        return [Notice("errors", f"💸 {reason}. Agents stay asleep until tomorrow (WIB).")]

    def _digest(self, now: datetime) -> list[Notice]:
        local = now + WIB
        if local.time() < self._summary_at or not wanted(Notice("trades", ""), self._level):
            return []
        day = (wib_day(now) - timedelta(days=1)).isoformat()
        if self._sent("daily_summary", day):
            return []
        # Dibangun dulu baru ditandai: error saat membaca journal dicoba lagi tick berikutnya.
        text = build_digest(self._trades, date.fromisoformat(day), currency=self._currency)
        self._once_per_day("daily_summary", day, now)
        return [Notice("trades", text)]

    def _skip_past_digest(self, now: datetime) -> None:
        """Start pertama setelah jam kirim: ringkasan kemarin (sebelum TAOS memantau) dilewati."""
        if (now + WIB).time() >= self._summary_at:
            day = (wib_day(now) - timedelta(days=1)).isoformat()
            self._once_per_day("daily_summary", day, now)

    def _sent(self, kind: str, day: str) -> bool:
        row = self._state.execute(
            "SELECT 1 FROM notify_daily WHERE kind = ? AND day = ?", (kind, day)
        ).fetchone()
        return row is not None
