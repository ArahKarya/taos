"""U3 review M3: anggaran audit penolakan per (origin, peer, login), baris agregat, daemon aman."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from taos.journal import db
from taos.webactions.store import REFUSAL_BUDGET, ActionStore, Who

NOW = datetime(2026, 11, 12, 5, 30, tzinfo=UTC)
A = Who(None, None, None, "100.64.0.1")
B = Who(None, None, None, "100.64.0.2")


def _store(tmp_path: Path, now: list[datetime]) -> ActionStore:
    path = tmp_path / "state.db"
    db.open_database(path, "state").close()
    return ActionStore(path, clock=lambda: now[0])


def _rows(tmp_path: Path) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(tmp_path / "state.db")) as conn:
        return conn.execute(
            "SELECT peer, origin, result_code, suppressed, detail FROM ui_actions ORDER BY rowid"
        ).fetchall()


def test_flood_from_one_peer_is_summarised_not_dropped(tmp_path: Path) -> None:
    now = [NOW]
    store = _store(tmp_path, now)
    budget = REFUSAL_BUDGET["dashboard"]

    for _ in range(budget + 5):
        store.refusal("kill", A, "forbidden", "bad origin")
    store.refusal("kill", B, "forbidden", "bad origin")
    store.refusal("kill", A, "not_operator", "daemon said no", origin="daemon")

    rows = _rows(tmp_path)
    plain_a = [r for r in rows if r[0] == A.peer and r[1] == "dashboard" and r[3] == 0]
    aggregate = [r for r in rows if r[2] == "refusals_suppressed"]
    assert len(plain_a) == budget
    assert aggregate == [(A.peer, "dashboard", "refusals_suppressed", 5,
                          "suppressed 5 refusals from peer 100.64.0.1 (login -)")]  # fmt: skip
    # Peer lain dan penolakan daemon tidak tersingkir oleh banjir peer A.
    assert (B.peer, "dashboard", "forbidden", 0, "bad origin") in rows
    assert (A.peer, "daemon", "not_operator", 0, "daemon said no") in rows


def test_new_hour_gets_a_new_budget_and_aggregate(tmp_path: Path) -> None:
    now = [NOW]
    store = _store(tmp_path, now)
    budget = REFUSAL_BUDGET["dashboard"]
    for _ in range(budget + 1):
        store.refusal("kill", A, "forbidden", None)
    now[0] = NOW + timedelta(minutes=61)
    store.refusal("kill", A, "forbidden", None)

    rows = _rows(tmp_path)
    assert sum(1 for r in rows if r[2] == "refusals_suppressed") == 1
    assert rows[-1][3] == 0  # jam baru: tercatat penuh lagi


def test_daemon_refusals_have_their_own_budget(tmp_path: Path) -> None:
    now = [NOW]
    store = _store(tmp_path, now)
    for _ in range(REFUSAL_BUDGET["dashboard"] * 3):
        store.refusal("kill", A, "forbidden", None)

    for _ in range(REFUSAL_BUDGET["daemon"]):
        store.refusal("kill", A, "not_operator", None, origin="daemon")

    daemon = [r for r in _rows(tmp_path) if r[1] == "daemon"]
    assert len(daemon) == REFUSAL_BUDGET["daemon"]
    assert all(r[3] == 0 for r in daemon)
