"""Tabel `strategy_versions` (state.db, U4b, B62): riwayat terbatas SKILL.md dari web.

Ditulis daemon saja; dashboard membaca `mode=ro` untuk daftar versi, diff, dan pulihkan. Per
strategi: `KEEP` baris `staged` dan `KEEP` baris created/saved/restored (yang tertua dipangkas di
tiap tulisan); `activated`/`baseline`/`archived` tidak pernah dipangkas (review L5).
"""

import hashlib
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from taos.journal import db
from taos.journal.db import transaction
from taos.skills.source_check import raw_status

KEEP = 30
Kind = Literal["baseline", "created", "saved", "staged", "activated", "archived", "restored"]
_COLUMNS = (
    "id, name, sha256, kind, status, bytes, content, login, action_id, base_sha256, created_at"
)


# Review L5: jejak yang tidak pernah dipangkas (apa yang benar-benar aktif, isi sebelum web, dan
# arsip); `staged` punya kuota sendiri agar banjir draf tidak menggeser versi tersimpan.
PROTECTED = ("activated", "baseline", "archived")
_BUCKETS = ("kind = 'staged'",
            f"kind NOT IN ('staged', {', '.join(repr(k) for k in PROTECTED)})")  # fmt: skip


def _prune(conn: sqlite3.Connection, name: str) -> None:
    for clause in _BUCKETS:
        conn.execute(
            f"DELETE FROM strategy_versions WHERE name = ? AND {clause} AND id NOT IN"  # noqa: S608
            f" (SELECT id FROM strategy_versions WHERE name = ? AND {clause}"
            " ORDER BY id DESC LIMIT ?)",
            (name, name, KEEP),
        )


@dataclass(frozen=True)
class Version:
    id: int
    name: str
    sha256: str
    kind: str
    status: str | None
    size: int
    content: str
    login: str | None
    action_id: str | None
    base_sha256: str | None
    created_at: str


@dataclass(frozen=True)
class Author:
    login: str | None
    action_id: str | None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _version(row: tuple[object, ...]) -> Version:
    vid, name, sha, kind, status, size, content, login, action, base, created = row
    return Version(int(str(vid)), str(name), str(sha), str(kind),
                   None if status is None else str(status), int(str(size)), str(content),
                   None if login is None else str(login), None if action is None else str(action),
                   None if base is None else str(base), str(created))  # fmt: skip


class VersionStore:
    def __init__(self, state_db: Path, *, clock: Callable[[], datetime] = _utcnow) -> None:
        self._path = state_db
        self._clock = clock
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        return db.open_database(self._path, "state")

    def add(
        self, name: str, content: str, kind: Kind, author: Author, *, base_sha256: str | None = None
    ) -> int:
        raw = content.encode("utf-8")
        with self._lock, closing(self._connect()) as conn, transaction(conn):
            cursor = conn.execute(
                "INSERT INTO strategy_versions (name, sha256, kind, status, bytes, content, login,"
                " action_id, base_sha256, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, hashlib.sha256(raw).hexdigest(), kind, raw_status(content), len(raw),
                 content, author.login, author.action_id, base_sha256,
                 self._clock().isoformat()),
            )  # fmt: skip
            _prune(conn, name)
            return int(cursor.lastrowid or 0)

    def ensure_baseline(self, name: str, content: str, author: Author) -> None:
        """Isi berkas yang akan diganti tapi belum ada di riwayat (edit CLI/shell/agent)."""
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM strategy_versions WHERE name = ? AND sha256 = ? AND kind != 'staged'"
                " LIMIT 1",
                (name, digest),
            ).fetchone()
        if row is None:
            self.add(name, content, "baseline", author)

    def get(self, name: str, version_id: int) -> Version | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM strategy_versions WHERE name = ? AND id = ?",  # noqa: S608
                (name, version_id),
            ).fetchone()
        return None if row is None else _version(row)

    def written_since(self, name: str, since: str) -> bool:
        """Ada tulisan U4 (selain baseline) untuk strategi ini sesudah `since`."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM strategy_versions WHERE name = ? AND created_at > ?"
                " AND kind != 'baseline' LIMIT 1",
                (name, since),
            ).fetchone()
        return row is not None
