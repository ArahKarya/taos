"""Registri percobaan untuk CLI backtest (Q1 §2, B64): baca `mode=ro`, tulis hanya bila diminta.

Hitungan dibaca read-only agar anak job web (`--no-record`) tidak pernah menulis state.db, bahkan
migrasi. DB yang belum ada atau belum bermigrasi 0019 berarti belum ada percobaan tercatat.
Pencatatan memakai `open_database` (migrasi) dan hanya dipanggil setelah run berhasil.
"""

import sqlite3
from contextlib import closing
from datetime import datetime

from taos.backtest.edge import TrialPlan
from taos.config.profile import ProfilePaths
from taos.eval.trials import count_trials_with, record_trial
from taos.journal import db

__all__ = ["TrialLogError", "record", "trials_including"]


class TrialLogError(Exception):
    """Registri tak terbaca/tertulis: hasil tidak dilaporkan (koreksi p jadi terlalu longgar)."""


def open_readonly(paths: ProfilePaths) -> sqlite3.Connection | None:
    if not paths.state_db.exists():
        return None
    conn = sqlite3.connect(f"{paths.state_db.resolve().as_uri()}?mode=ro", uri=True)
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'strategy_trials'"
    ).fetchone()
    if found is None:
        conn.close()
        return None
    return conn


def trials_including(paths: ProfilePaths, plan: TrialPlan) -> int:
    """Percobaan strategi ini termasuk `plan` (bila (spec, grid)-nya baru)."""
    try:
        conn = open_readonly(paths)
        if conn is None:
            return max(1, plan.configs)
        with closing(conn):
            return count_trials_with(conn, plan.trial("cli"))
    except sqlite3.Error as exc:
        raise TrialLogError(f"cannot read the trial registry: {exc}") from None


def record(paths: ProfilePaths, plan: TrialPlan, *, now: datetime) -> None:
    try:
        with closing(db.open_database(paths.state_db, "state")) as conn:
            record_trial(conn, plan.trial("cli"), now=now)
    except (sqlite3.Error, db.SchemaTooNewError, OSError) as exc:
        raise TrialLogError(f"cannot record the trial: {exc}") from None
