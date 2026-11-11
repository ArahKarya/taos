"""Koneksi SQLite dan migrasi SQL bernomor untuk `trades.db` dan `state.db`."""

import itertools
import re
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from importlib.resources.abc import Traversable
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


class DuplicateMigrationError(RuntimeError):
    """Dua file migrasi memakai nomor versi yang sama di satu jenis database."""


class SchemaTooNewError(RuntimeError):
    """DB dibuat oleh versi TAOS yang lebih baru; skemanya tidak dikenal kode ini."""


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


def connect(path: Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Buka koneksi dengan pragma wajib. Mode autocommit: transaksi selalu eksplisit.

    `check_same_thread=False` hanya untuk koneksi yang aksesnya diserialkan oleh pemiliknya
    (mis. OMS dan stop guardian berbagi lock profil yang sama).
    """
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=check_same_thread)
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def load_migrations(kind: DatabaseKind, *, folder: Traversable | None = None) -> list[Migration]:
    """Baca file `NNNN_nama.sql` dari paket `taos.journal.migrations.<kind>`, urut nomor.

    `folder` hanya untuk test. Nomor ganda ditolak: `apply_one` akan menganggap file kedua
    "sudah diterapkan proses lain" dan melewatinya tanpa suara (review B15, H1).
    """
    source = folder or resources.files("taos.journal.migrations").joinpath(_check_kind(kind))
    migrations: list[Migration] = []
    for entry in source.iterdir():
        match = _MIGRATION_FILE.match(entry.name)
        if match is None:
            continue
        sql = entry.read_text(encoding="utf-8")
        migrations.append(Migration(int(match.group(1)), match.group(2), sql))
    ordered = sorted(migrations, key=lambda m: (m.version, m.name))
    _refuse_duplicates(ordered)
    return ordered


def _refuse_duplicates(ordered: list[Migration]) -> None:
    for previous, current in itertools.pairwise(ordered):
        if previous.version == current.version:
            raise DuplicateMigrationError(
                f"migration {current.version:04d} is defined twice:"
                f" {previous.name} and {current.name}; renumber one of them"
            )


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
    return [m.version for m in migrations if m.version > done and apply_one(conn, m)]


def apply_one(conn: sqlite3.Connection, migration: Migration) -> bool:
    """Terapkan satu migrasi. False jika proses lain sudah menerapkannya lebih dulu."""
    applied_at = datetime.now(UTC).isoformat()
    # BEGIN IMMEDIATE mengunci penulis lain sampai COMMIT, sehingga dua proses yang start
    # bersamaan berjalan bergiliran. executescript tidak menerima parameter; nilai di bawah
    # berasal dari nama file migrasi yang sudah divalidasi regex, bukan input pengguna.
    script = (
        "BEGIN IMMEDIATE;\n"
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
        if current_version(conn) >= migration.version:
            return False  # kalah balapan: proses lain sudah menerapkannya
        raise
    return True


def migrate(conn: sqlite3.Connection, kind: DatabaseKind) -> list[int]:
    return apply_migrations(conn, load_migrations(kind))


def migration_status(conn: sqlite3.Connection, kind: DatabaseKind) -> MigrationStatus:
    migrations = load_migrations(kind)
    latest = migrations[-1].version if migrations else 0
    return MigrationStatus(current=current_version(conn), latest=latest)


def open_database(
    path: Path, kind: DatabaseKind, *, check_same_thread: bool = True
) -> sqlite3.Connection:
    """Buka DB profil dan pastikan migrasinya mutakhir. DB yang lebih baru dari kode ditolak."""
    checked = _check_kind(kind)
    conn = connect(path, check_same_thread=check_same_thread)
    try:
        status = migration_status(conn, checked)
        if status.current > status.latest:
            raise SchemaTooNewError(
                f"{path.name} has schema version {status.current}, but this TAOS only knows "
                f"up to {status.latest}; upgrade TAOS"
            )
        migrate(conn, checked)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    """Koneksi `db.connect` autocommit: transaksi selalu eksplisit."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        # Termasuk COMMIT yang gagal (SQLITE_BUSY): koneksi tidak boleh tertinggal di tengah
        # transaksi, atau setiap BEGIN berikutnya gagal (review #81 r2, L1).
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
