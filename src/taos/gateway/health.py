"""Kesehatan venue dari tabel `reconciliations`: selisih, error beruntun, data basi (#70)."""

import sqlite3
from datetime import datetime, timedelta

from taos.gateway.notices import BATCH, Notice, dicts

ERROR_STREAK = 3  # 1-2 kegagalan jaringan rumah itu biasa; tiga beruntun = layak diberitahu
STALE_AFTER = timedelta(minutes=10)  # loop rekonsiliasi 60 s; 10 menit tanpa hasil = macet


class ReconciliationWatch:
    """Membaca baris rekonsiliasi baru; menyimpan status beruntun per venue di memori."""

    def __init__(self, venues: tuple[str, ...] | None = None) -> None:
        # None: semua venue di journal; selain itu hanya venue profil (riwayat venue lama diam).
        self._venues = None if venues is None else frozenset(venues)
        self._errors: dict[str, int] = {}
        self._mismatch: dict[str, str] = {}
        self._stale: set[str] = set()

    def snapshot(self) -> tuple[dict[str, int], dict[str, str], set[str]]:
        return dict(self._errors), dict(self._mismatch), set(self._stale)

    def restore(self, state: tuple[dict[str, int], dict[str, str], set[str]]) -> None:
        """Dipanggil bila commit tahap gagal: baris yang sama dibaca ulang tanpa dedupe palsu."""
        self._errors, self._mismatch, self._stale = dict(state[0]), dict(state[1]), set(state[2])

    def read(self, conn: sqlite3.Connection, cursor: int) -> tuple[list[Notice], int]:
        rows = conn.execute(
            "SELECT rowid, venue, status, diffs_json FROM reconciliations"
            " WHERE rowid > ? ORDER BY rowid LIMIT ?",
            (cursor, BATCH),
        ).fetchall()
        notices: list[Notice] = []
        for _rowid, venue, status, diffs in rows:
            if self._venues is not None and str(venue) not in self._venues:
                continue
            notice = self._on_result(str(venue), str(status), str(diffs))
            if notice is not None:
                notices.append(notice)
        return notices, int(rows[-1][0]) if rows else cursor

    def _on_result(self, venue: str, status: str, diffs: str) -> Notice | None:
        if status == "error":
            return self._on_error(venue, diffs)
        streak = self._errors.pop(venue, 0)
        if status == "mismatch":
            return self._on_mismatch(venue, diffs)
        if self._mismatch.pop(venue, None) is not None:
            return Notice("errors", f"✅ Venue {venue}: reconciliation matches again")
        if streak >= ERROR_STREAK:
            return Notice("errors", f"✅ Venue {venue}: reconciliation recovered")
        return None

    def _on_error(self, venue: str, diffs: str) -> Notice | None:
        count = self._errors.get(venue, 0) + 1
        self._errors[venue] = count
        if count != ERROR_STREAK:
            return None
        return Notice(
            "errors",
            f"⚠️ Venue {venue}: reconciliation failing {count} times in a row"
            f" ({_summary(diffs)}). New orders are blocked until it recovers.",
        )

    def _on_mismatch(self, venue: str, diffs: str) -> Notice | None:
        # Loop mencatat tiap 60 s: selisih yang sama tidak diulang tiap menit (review #81, M4).
        summary = _summary(diffs)
        if self._mismatch.get(venue) == summary:
            return None
        self._mismatch[venue] = summary
        return Notice(
            "errors",
            f"🚨 Reconciliation mismatch on {venue}: {summary}."
            " New orders on this venue are blocked; check `taos status`.",
        )

    def stale(self, conn: sqlite3.Connection, now: datetime) -> list[Notice]:
        rows = conn.execute("SELECT venue, MAX(at) FROM reconciliations GROUP BY venue").fetchall()
        notices: list[Notice] = []
        for venue, at in rows:
            name = str(venue)
            if self._venues is not None and name not in self._venues:
                continue
            age = now - datetime.fromisoformat(str(at))
            if age < STALE_AFTER:
                self._stale.discard(name)
                continue
            if name not in self._stale:
                self._stale.add(name)
                minutes = int(age.total_seconds() // 60)
                notices.append(
                    Notice(
                        "errors",
                        f"⚠️ Venue {name}: data stale, no reconciliation for {minutes} min."
                        " New orders are blocked (R5).",
                    )
                )
        return notices


def _summary(diffs_json: str, limit: int = 3) -> str:
    diffs = dicts(diffs_json)
    if not diffs:
        return "no details"
    parts = [", ".join(f"{k}={v}" for k, v in item.items()) for item in diffs[:limit]]
    more = f" (+{len(diffs) - limit} more)" if len(diffs) > limit else ""
    return "; ".join(parts) + more
