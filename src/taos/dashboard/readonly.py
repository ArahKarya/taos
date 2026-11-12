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


def ro_uri(path: Path, *, immutable: bool = False) -> str:
    return f"file:{path.resolve()}?mode=ro" + ("&immutable=1" if immutable else "")


def open_readonly(path: Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> sqlite3.Connection:
    """Buka DB tanpa hak tulis; DB yang tidak ada adalah error, bukan dibuat.

    Dashboard sebagai user terpisah (U3, B60) tidak boleh menulis `-shm`: dengan `-wal`/`-shm`
    hanya-baca SQLite memakai indeks WAL di heap dan tetap konsisten. Saat daemon berhenti SQLite
    menghapus keduanya, dan pembaca tanpa hak tulis tidak bisa memulai WAL lagi ("readonly
    database", atau "unable to open database file" di mount read-only systemd); hanya bila `-wal`
    memang TIDAK ada (DB diam) DB dibuka `immutable=1`.
    """
    if not path.is_file():
        raise FileNotFoundError(f"{path.name} does not exist yet")
    try:
        return _open(path, timeout_s, immutable=False)
    except sqlite3.OperationalError as exc:
        # EACCES (bit izin) = "readonly database"; EROFS (`ReadOnlyPaths=` unit dashboard) =
        # "unable to open database file" karena -shm tidak bisa dibuat. Keduanya: DB diam.
        quiescent_errors = ("readonly", "unable to open database file")
        if (
            not any(m in str(exc) for m in quiescent_errors)
            or path.with_name(f"{path.name}-wal").exists()
        ):
            raise
    return _open(path, timeout_s, immutable=True)


def _open(path: Path, timeout_s: float, *, immutable: bool) -> sqlite3.Connection:
    uri = ro_uri(path, immutable=immutable)
    conn = sqlite3.connect(uri, uri=True, timeout=timeout_s, isolation_level=None)
    try:
        conn.execute("PRAGMA query_only = ON")
        # Bacaan pertama memaksa SQLite membuka WAL sekarang, bukan di tengah query handler.
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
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
