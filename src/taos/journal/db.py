"""Koneksi SQLite dan migrasi SQL bernomor untuk `trades.db` dan `state.db`."""

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Literal, get_args

DatabaseKind = Literal["trades", "state"]
DATABASE_KINDS: tuple[DatabaseKind, ...] = get_args(DatabaseKind)

BUSY_TIMEOUT_MS = 5000
_MIGRATION_FILE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")
_SCHEMA_VERSION_DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


@dataclass(frozen=True)
class MigrationStatus:
    current: int
    latest: int

    @property
    def is_current(self) -> bool:
        return self.current == self.latest


def _check_kind(kind: str) -> DatabaseKind:
    for known in DATABASE_KINDS:
        if kind == known:
            return known
    raise ValueError(f"unknown database kind {kind!r}; expected one of {DATABASE_KINDS}")


def connect(path: Path) -> sqlite3.Connection:
    """Buka koneksi dengan pragma wajib. Mode autocommit: transaksi selalu eksplisit."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def load_migrations(kind: DatabaseKind) -> list[Migration]:
    """Baca file `NNNN_nama.sql` dari paket `taos.journal.migrations.<kind>`, urut nomor."""
    folder = resources.files("taos.journal.migrations").joinpath(_check_kind(kind))
    migrations: list[Migration] = []
    for entry in folder.iterdir():
        match = _MIGRATION_FILE.match(entry.name)
        if match is None:
            continue
        sql = entry.read_text(encoding="utf-8")
        migrations.append(Migration(int(match.group(1)), match.group(2), sql))
    return sorted(migrations, key=lambda m: m.version)


def current_version(conn: sqlite3.Connection) -> int:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if exists is None:
        return 0
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()
    return int(row[0])


def apply_migrations(conn: sqlite3.Connection, migrations: list[Migration]) -> list[int]:
    """Jalankan migrasi yang belum tercatat, masing-masing dalam satu transaksi."""
    conn.execute(_SCHEMA_VERSION_DDL)
    done = current_version(conn)
    applied: list[int] = []
    for migration in migrations:
        if migration.version <= done:
            continue
        _apply_one(conn, migration)
        applied.append(migration.version)
    return applied


def _apply_one(conn: sqlite3.Connection, migration: Migration) -> None:
    applied_at = datetime.now(UTC).isoformat()
    # executescript tidak menerima parameter; nilai berasal dari kode sendiri, bukan input.
    script = (
        "BEGIN;\n"
        f"{migration.sql}\n;\n"
        "INSERT INTO schema_version (version, name, applied_at) VALUES "
        f"({migration.version}, '{migration.name}', '{applied_at}');\n"
        "COMMIT;"
    )
    try:
        conn.executescript(script)
    except sqlite3.Error:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def migrate(conn: sqlite3.Connection, kind: DatabaseKind) -> list[int]:
    return apply_migrations(conn, load_migrations(kind))


def migration_status(conn: sqlite3.Connection, kind: DatabaseKind) -> MigrationStatus:
    migrations = load_migrations(kind)
    latest = migrations[-1].version if migrations else 0
    return MigrationStatus(current=current_version(conn), latest=latest)


def open_database(path: Path, kind: DatabaseKind) -> sqlite3.Connection:
    """Buka DB profil dan pastikan migrasinya mutakhir."""
    checked = _check_kind(kind)
    conn = connect(path)
    try:
        migrate(conn, checked)
    except BaseException:
        conn.close()
        raise
    return conn
