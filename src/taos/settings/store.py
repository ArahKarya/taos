"""Tabel `settings_changes` (audit) dan `settings_staged` (delay pelonggaran) di state.db."""

import json
import secrets
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from taos.journal import db
from taos.journal.db import transaction
from taos.settings.patch import Op, Staged

MAX_DETAIL = 300


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Record:
    kind: str
    action_id: str | None = None
    login: str | None = None
    paths: tuple[str, ...] = ()
    secret: str | None = None
    hashes: tuple[str | None, str | None, str | None, str | None] = (None, None, None, None)
    backup: str | None = None
    diff: object = None
    detail: str | None = None


@dataclass(frozen=True)
class StagedRow:
    id: str
    path: str
    op: Op
    value: object
    old: object
    login: str | None
    action_id: str | None
    created_at: datetime
    due_at: datetime

    def staged(self) -> Staged:
        return Staged(self.path, self.op, self.value, self.old)


@dataclass
class SettingsStore:
    path: Path
    clock: Callable[[], datetime] = _utcnow

    def _connect(self) -> sqlite3.Connection:
        return db.open_database(self.path, "state")

    def record(self, rec: Record, conn: sqlite3.Connection | None = None) -> str:
        record_id = f"sc-{secrets.token_hex(8)}"
        row = (record_id, rec.kind, rec.action_id, rec.login, json.dumps(list(rec.paths)),
               rec.secret, *rec.hashes, rec.backup,
               None if rec.diff is None else json.dumps(rec.diff, default=str)[:16384],
               None if rec.detail is None else rec.detail[:MAX_DETAIL],
               self.clock().isoformat())  # fmt: skip
        sql = ("INSERT INTO settings_changes (id, kind, action_id, login, paths, secret,"
               " old_file_hash, new_file_hash, old_config_hash, new_config_hash, backup, diff,"
               " detail, created_at)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")  # fmt: skip
        if conn is not None:
            conn.execute(sql, row)
            return record_id
        with closing(self._connect()) as own, transaction(own):
            own.execute(sql, row)
        return record_id

    # --- staged ----------------------------------------------------------------------------

    def pending(self) -> list[StagedRow]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, path, op, value, old, login, action_id, created_at, due_at"
                " FROM settings_staged WHERE status = 'pending' ORDER BY due_at, id"
            ).fetchall()
        return [_staged(r) for r in rows]

    def stage(self, items: Sequence[Staged], *, login: str | None, action_id: str,
              delay_s: int) -> list[tuple[str, datetime]]:  # fmt: skip
        """Ganti baris pending per path (jam mulai ulang) — perubahan kecil berulang tidak
        pernah mempersingkat tunggu."""
        now = self.clock()
        due = now + timedelta(seconds=delay_s)
        out: list[tuple[str, datetime]] = []
        with closing(self._connect()) as conn, transaction(conn):
            for item in items:
                self._close(conn, item.path, "superseded", "replaced by a newer change")
                staged_id = f"st-{secrets.token_hex(8)}"
                conn.execute(
                    "INSERT INTO settings_staged (id, path, op, value, old, login, action_id,"
                    " status, created_at, due_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                    (staged_id, item.path, item.op, json.dumps(item.value), json.dumps(item.old),
                     login, action_id, now.isoformat(), due.isoformat()),
                )  # fmt: skip
                out.append((staged_id, due))
        return out

    def supersede(self, paths: Sequence[str], detail: str) -> list[str]:
        with closing(self._connect()) as conn, transaction(conn):
            return [p for p in paths if self._close(conn, p, "superseded", detail)]

    def _close(self, conn: sqlite3.Connection, path: str, status: str, detail: str) -> bool:
        cursor = conn.execute(
            "UPDATE settings_staged SET status = ?, finished_at = ?, detail = ?"
            " WHERE path = ? AND status = 'pending'",
            (status, self.clock().isoformat(), detail[:MAX_DETAIL], path),
        )
        return cursor.rowcount > 0

    def finish(self, staged_id: str, status: str, detail: str | None = None) -> bool:
        with closing(self._connect()) as conn, transaction(conn):
            cursor = conn.execute(
                "UPDATE settings_staged SET status = ?, finished_at = ?, detail = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, self.clock().isoformat(), (detail or "")[:MAX_DETAIL] or None, staged_id),
            )
            return cursor.rowcount > 0

    def get(self, staged_id: str) -> StagedRow | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, path, op, value, old, login, action_id, created_at, due_at"
                " FROM settings_staged WHERE id = ? AND status = 'pending'", (staged_id,),
            ).fetchone()  # fmt: skip
        return _staged(row) if row else None

    def last_secret_change(self) -> dict[str, str]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT secret, MAX(created_at) FROM settings_changes WHERE secret IS NOT NULL"
                " GROUP BY secret"
            ).fetchall()
        return {str(r[0]): str(r[1]) for r in rows}


def _staged(row: tuple[Any, ...]) -> StagedRow:
    return StagedRow(
        str(row[0]), str(row[1]), cast("Op", row[2]), json.loads(row[3]),
        json.loads(row[4]) if row[4] else None, row[5], row[6],
        datetime.fromisoformat(row[7]), datetime.fromisoformat(row[8]),
    )  # fmt: skip
