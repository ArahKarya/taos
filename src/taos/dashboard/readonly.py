"""Koneksi SQLite hanya-baca untuk dashboard (B46).

`mode=ro` membuat SQLite sendiri menolak setiap tulisan, dan `query_only` menjadi lapis kedua.
Dashboard tidak pernah memakai `db.open_database`, yang menjalankan migrasi (menulis).
"""

import sqlite3
from pathlib import Path

from taos.journal import db

DEFAULT_TIMEOUT_S = 2.0


class SchemaNotReadyError(RuntimeError):
    """Skema DB belum dimigrasi (atau lebih baru dari kode ini): datanya tidak bisa dibaca aman."""


def ro_uri(path: Path) -> str:
    return f"file:{path.resolve()}?mode=ro"


def open_readonly(path: Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> sqlite3.Connection:
    """Buka DB tanpa hak tulis; DB yang tidak ada adalah error, bukan dibuat."""
    if not path.is_file():
        raise FileNotFoundError(f"{path.name} does not exist yet")
    conn = sqlite3.connect(ro_uri(path), uri=True, timeout=timeout_s, isolation_level=None)
    try:
        conn.execute("PRAGMA query_only = ON")
    except BaseException:
        conn.close()
        raise
    return conn


def require_current_schema(conn: sqlite3.Connection, kind: db.DatabaseKind) -> None:
    status = db.migration_status(conn, kind)
    if status.current < status.latest:
        raise SchemaNotReadyError(
            f"{kind}.db is at schema {status.current} of {status.latest} (not migrated yet);"
            " start `taos run` once to migrate"
        )
    if status.current > status.latest:
        raise SchemaNotReadyError(
            f"{kind}.db schema {status.current} is newer than this TAOS ({status.latest})"
        )
