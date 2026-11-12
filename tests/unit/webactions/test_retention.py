"""U3 review L9: baris aksi web, chat, dan backtest > 180 hari dihapus; yang berjalan tidak."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from taos.journal import db
from taos.webactions.retention import RETENTION_DAYS, prune

NOW = datetime(2026, 11, 12, tzinfo=UTC)
OLD = (NOW - timedelta(days=RETENTION_DAYS + 1)).isoformat()
NEW = (NOW - timedelta(days=RETENTION_DAYS - 1)).isoformat()


def _seed(path: Path) -> None:
    db.open_database(path, "state").close()
    with closing(sqlite3.connect(path)) as conn, conn:
        for rid, at, status in (("a1", OLD, "done"), ("a2", NEW, "done"), ("a3", OLD, "pending")):
            conn.execute("INSERT INTO ui_actions (id, action, status, created_at)"
                         " VALUES (?, 'kill', ?, ?)", (rid, status, at))  # fmt: skip
        for tid, at in (("t1", OLD), ("t2", NEW)):
            conn.execute("INSERT INTO web_chat_turns (id, login, prompt, status, created_at)"
                         " VALUES (?, 'a', 'p', 'done', ?)", (tid, at))  # fmt: skip
        for jid, at, status in (("b1", OLD, "done"), ("b2", OLD, "running"), ("b3", NEW, "done")):
            conn.execute("INSERT INTO backtest_jobs (id, strategy, mode, params, status,"
                         " created_at) VALUES (?, 's', 'run', '{}', ?, ?)",
                         (jid, status, at))  # fmt: skip


def _ids(path: Path, table: str) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return [r[0] for r in conn.execute(f"SELECT id FROM {table} ORDER BY id")]  # noqa: S608


def test_prune_removes_only_old_finished_rows(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _seed(path)

    removed = prune(path, NOW)

    assert removed == 3
    assert _ids(path, "ui_actions") == ["a2", "a3"]
    assert _ids(path, "web_chat_turns") == ["t2"]
    assert _ids(path, "backtest_jobs") == ["b2", "b3"]
    assert prune(path, NOW) == 0  # idempoten
