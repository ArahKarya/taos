"""U3 (B60): pembaca dashboard tanpa hak tulis apa pun di folder profil tetap membaca journal WAL.

Simulasi lokal dengan bit pemilik (proses test = pemilik berkas): DB, `-wal`, `-shm` 0444 dan
folder 0555, persis hak user `taos-dash` di Pi (grup baca saja). Penulis memegang deskriptor rw
yang dibuka sebelum chmod, sama seperti daemon. Di bawah root bit izin tidak berlaku: dilewati.
"""

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.dashboard.readonly import open_readonly

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="root mengabaikan bit izin")


def _lock_down(folder: Path) -> None:
    for entry in folder.iterdir():
        entry.chmod(0o444)
    folder.chmod(0o555)


def _unlock(folder: Path) -> None:
    folder.chmod(0o755)
    for entry in folder.iterdir():
        entry.chmod(0o644)


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    target = tmp_path / "p"
    target.mkdir()
    yield target
    _unlock(target)


def _writer(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("CREATE TABLE t (a INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    return conn


def test_reader_without_write_access_sees_live_commits(folder: Path) -> None:
    db = folder / "trades.db"
    writer = _writer(db)
    _lock_down(folder)
    reader = open_readonly(db)
    try:
        assert reader.execute("SELECT count(*) FROM t").fetchone() == (1,)
        writer.execute("INSERT INTO t VALUES (2)")  # daemon menulis lewat fd rw yang lama
        assert reader.execute("SELECT count(*) FROM t").fetchone() == (2,)
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("INSERT INTO t VALUES (3)")
    finally:
        reader.close()
        _unlock(folder)
        writer.close()


def test_reader_without_write_access_reads_quiescent_db(folder: Path) -> None:
    db = folder / "trades.db"
    _writer(db).close()  # daemon berhenti: -wal/-shm dihapus SQLite
    assert not (folder / "trades.db-wal").exists()
    _lock_down(folder)
    reader = open_readonly(db)
    try:
        assert reader.execute("SELECT count(*) FROM t").fetchone() == (1,)
    finally:
        reader.close()
    assert sorted(p.name for p in folder.iterdir()) == ["trades.db"]  # tidak ada yang dibuat


def test_sabotage_without_fallback_quiescent_db_is_unreadable(folder: Path) -> None:
    """Bukti bahwa fallback `immutable` memang diperlukan (bukan kebetulan lulus)."""
    db = folder / "trades.db"
    _writer(db).close()
    _lock_down(folder)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("SELECT count(*) FROM t").fetchone()
    finally:
        conn.close()


def test_quiescent_db_on_a_read_only_mount_falls_back_to_immutable(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gladi Linux: di dalam sandbox unit dashboard (`ReadOnlyPaths=/var/lib/taos`, EROFS) SQLite
    # tidak melapor "readonly database" melainkan "unable to open database file" saat -shm tidak
    # bisa dibuat. Fallback `immutable` tidak terpicu: setiap profil yang daemonnya berhenti
    # menjawab 503 "trades.db is not readable". EROFS ditiru di tingkat koneksi pertama.
    db = folder / "trades.db"
    writer = _writer(db)
    writer.close()  # daemon berhenti: -wal/-shm dihapus
    _lock_down(folder)
    real = sqlite3.connect

    def connect(database: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        if "immutable=1" not in database:
            raise sqlite3.OperationalError("unable to open database file")
        return real(database, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("taos.dashboard.readonly.sqlite3.connect", connect)

    reader = open_readonly(db)
    try:
        assert reader.execute("SELECT count(*) FROM t").fetchone() == (1,)
    finally:
        reader.close()
