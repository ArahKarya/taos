"""Retensi tabel aksi web (review U3 L9): baris > 180 hari dihapus saat daemon start.

Berlaku untuk `ui_actions` (jejak audit `web_action` + kunci idempotensi; kunci lebih tua dari
masa ini tidak lagi bisa diulang), `web_chat_turns`, dan `backtest_jobs` yang sudah selesai.
Baris yang masih berjalan (`pending`, `queued`, `running`) tidak pernah dihapus.
"""

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from taos.journal import db
from taos.journal.db import transaction

RETENTION_DAYS = 180
_STATEMENTS = (
    "DELETE FROM ui_actions WHERE created_at < ? AND status != 'pending'",
    "DELETE FROM web_chat_turns WHERE created_at < ? AND status != 'pending'",
    "DELETE FROM backtest_jobs WHERE created_at < ? AND status NOT IN ('queued', 'running')",
)


def prune(state_db: Path, now: datetime, *, days: int = RETENTION_DAYS) -> int:
    """Jumlah baris yang dihapus."""
    cutoff = (now - timedelta(days=days)).isoformat()
    removed = 0
    with closing(db.open_database(state_db, "state")) as conn, transaction(conn):
        for statement in _STATEMENTS:
            removed += conn.execute(statement, (cutoff,)).rowcount
    return removed
