"""Ledger eksekusi job di state.db (FR-SCH-02): satu baris per (job, slot)."""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from taos.journal import db
from taos.journal.db import transaction

RunStatus = Literal["running", "ok", "error", "missed", "skipped"]
DETAIL_MAX = 300


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class RunRecord:
    job: str
    slot: datetime
    status: RunStatus
    attempts: int
    detail: str
    started_at: datetime
    finished_at: datetime | None


class RunLedger:
    """Satu koneksi per thread pemakai; semua tulis lewat transaksi eksplisit."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @classmethod
    def open(cls, state_db: Path) -> "RunLedger":
        return cls(db.open_database(state_db, "state", check_same_thread=False))

    def close(self) -> None:
        self._conn.close()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def claim(self, job: str, slot: datetime, *, retry_errors: bool = False) -> bool:
        """True bila slot ini milik pemanggil sekarang. Slot yang sudah tercatat ditolak, kecuali
        `retry_errors` dan percobaan sebelumnya berakhir error (strategi dicoba lagi)."""
        with transaction(self._conn):
            return self.claim_in_transaction(job, slot, retry_errors=retry_errors)

    def claim_in_transaction(self, job: str, slot: datetime, *, retry_errors: bool = False) -> bool:
        cursor = self._conn.execute(
            "INSERT OR IGNORE INTO scheduler_runs (job, slot, status, started_at)"
            " VALUES (?, ?, 'running', ?)",
            (job, slot.isoformat(), _now()),
        )
        if cursor.rowcount == 1:
            return True
        if not retry_errors:
            return False
        retried = self._conn.execute(
            "UPDATE scheduler_runs SET status = 'running', attempts = attempts + 1,"
            " started_at = ?, finished_at = NULL WHERE job = ? AND slot = ? AND status = 'error'",
            (_now(), job, slot.isoformat()),
        )
        return retried.rowcount == 1

    def record(self, job: str, slot: datetime, status: RunStatus, detail: str = "") -> None:
        """Slot yang tidak dijalankan (missed/skipped), dicatat agar terlihat di `taos jobs`."""
        self._conn.execute(
            "INSERT OR IGNORE INTO scheduler_runs (job, slot, status, detail, started_at,"
            " finished_at) VALUES (?, ?, ?, ?, ?, ?)",
            (job, slot.isoformat(), status, detail[:DETAIL_MAX], _now(), _now()),
        )

    def finish(self, job: str, slot: datetime, status: RunStatus, detail: str = "") -> None:
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE scheduler_runs SET status = ?, detail = ?, finished_at = ?"
                " WHERE job = ? AND slot = ?",
                (status, detail[:DETAIL_MAX], _now(), job, slot.isoformat()),
            )

    def last_slot(self, job: str) -> datetime | None:
        row = self._conn.execute(
            "SELECT MAX(slot) FROM scheduler_runs WHERE job = ?", (job,)
        ).fetchone()
        return datetime.fromisoformat(str(row[0])) if row and row[0] else None

    def recent(self, *, limit: int = 20, job: str | None = None) -> list[RunRecord]:
        sql = (
            "SELECT job, slot, status, attempts, detail, started_at, finished_at"
            " FROM scheduler_runs"
        )
        params: tuple[object, ...] = ()
        if job is not None:
            sql += " WHERE job = ?"
            params = (job,)
        rows = self._conn.execute(f"{sql} ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
        return [_record(row) for row in rows]


def _record(row: tuple[object, ...]) -> RunRecord:
    job, slot, status, attempts, detail, started, finished = row
    return RunRecord(
        job=str(job),
        slot=datetime.fromisoformat(str(slot)),
        status=status,  # type: ignore[arg-type]
        attempts=int(str(attempts)),
        detail=str(detail),
        started_at=datetime.fromisoformat(str(started)),
        finished_at=datetime.fromisoformat(str(finished)) if finished else None,
    )
