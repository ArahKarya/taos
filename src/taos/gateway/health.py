"""Kesehatan venue dari tabel `reconciliations`: selisih, error beruntun, data basi (#70)."""

import sqlite3
from datetime import datetime, timedelta

from taos.gateway.notices import BATCH, Notice, dicts

ERROR_STREAK = 3  # 1-2 kegagalan jaringan rumah itu biasa; tiga beruntun = layak diberitahu
STALE_AFTER = timedelta(minutes=10)  # loop rekonsiliasi 60 s; 10 menit tanpa hasil = macet


class ReconciliationWatch:
    """Membaca baris rekonsiliasi baru; menyimpan status beruntun per venue di memori."""

    def __init__(self) -> None:
        self._errors: dict[str, int] = {}
        self._stale: set[str] = set()

    def read(self, conn: sqlite3.Connection, cursor: int) -> tuple[list[Notice], int]:
        rows = conn.execute(
            "SELECT rowid, venue, status, diffs_json FROM reconciliations"
            " WHERE rowid > ? ORDER BY rowid LIMIT ?",
            (cursor, BATCH),
        ).fetchall()
        notices: list[Notice] = []
        for _rowid, venue, status, diffs in rows:
            notice = self._on_result(str(venue), str(status), str(diffs))
            if notice is not None:
                notices.append(notice)
        return notices, int(rows[-1][0]) if rows else cursor

    def _on_result(self, venue: str, status: str, diffs: str) -> Notice | None:
        if status == "error":
            count = self._errors.get(venue, 0) + 1
            self._errors[venue] = count
            if count == ERROR_STREAK:
                return Notice(
                    "errors",
                    f"⚠️ Venue {venue}: reconciliation failing {count} times in a row"
                    f" ({_summary(diffs)}). New orders are blocked until it recovers.",
                )
            return None
        streak = self._errors.pop(venue, 0)
        if status == "mismatch":
            return Notice(
                "errors",
                f"🚨 Reconciliation mismatch on {venue}: {_summary(diffs)}."
                " New orders on this venue are blocked; check `taos status`.",
            )
        if streak >= ERROR_STREAK:
            return Notice("errors", f"✅ Venue {venue}: reconciliation recovered")
        return None

    def stale(self, conn: sqlite3.Connection, now: datetime) -> list[Notice]:
        rows = conn.execute("SELECT venue, MAX(at) FROM reconciliations GROUP BY venue").fetchall()
        notices: list[Notice] = []
        for venue, at in rows:
            name = str(venue)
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
