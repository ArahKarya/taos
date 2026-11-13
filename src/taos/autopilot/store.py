"""Penulis `autopilot_state` + `autopilot_decisions` (state.db, A1 §4). Daemon dan CLI `off` saja.

Menyala lagi setelah `halted`/`off` hanya oleh operator (A1 §2): `sync_state` di start daemon
menyalakan autopilot bila config `enabled: true` DAN (state belum ada, state terakhir `off` karena
config, atau operator menulis `autopilot.enabled` dari web sesudah state itu). Autopilot sendiri
tidak pernah menulis `on`.
"""

import json
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

from taos.autopilot.view import (
    DISABLED,
    State,
    StateRow,
    Usage,
    decisions,
    last_changes,
    read_state,
    usage,
)
from taos.journal import db
from taos.journal.db import transaction

MAX_TEXT = 600
ENABLED = "enabled in config.yaml"
ENABLE_PATH = "autopilot.enabled"


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Decision:
    cycle_id: str
    action: str
    verdict: str
    strategy: str | None = None
    params: Mapping[str, object] | None = None
    reason: str | None = None
    detail: str | None = None
    llm_model: str | None = None
    prompt_sha: str | None = None


def _json(value: object) -> str:
    def default(item: object) -> object:
        return format(item, "f") if isinstance(item, Decimal) else str(item)

    return json.dumps(value, default=default, separators=(",", ":"))[:4000]


def _clip(text: str | None) -> str | None:
    return None if text is None else text[:MAX_TEXT]


class AutopilotStore:
    def __init__(
        self, state_db: Path, profile: str, *, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        self._path = state_db
        self._profile = profile
        self._clock = clock

    def _connect(self) -> sqlite3.Connection:
        return db.open_database(self._path, "state")

    def state(self) -> StateRow | None:
        with closing(self._connect()) as conn:
            return read_state(conn, self._profile)

    def set_state(self, state: State, reason: str) -> StateRow:
        since = self._clock().isoformat()
        with closing(self._connect()) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO autopilot_state (profile, state, reason, since) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (profile) DO UPDATE SET state = excluded.state,"
                " reason = excluded.reason, since = excluded.since",
                (self._profile, state, _clip(reason), since),
            )
        return StateRow(state, _clip(reason), since)

    def record(self, decision: Decision) -> int:
        params = None if decision.params is None else _json(dict(decision.params))
        with closing(self._connect()) as conn, transaction(conn):
            cursor = conn.execute(
                "INSERT INTO autopilot_decisions (cycle_id, at, action, strategy, params_json,"
                " reason, verdict, detail, llm_model, prompt_sha)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (decision.cycle_id, self._clock().isoformat(), decision.action[:32],
                 decision.strategy, params, _clip(decision.reason), decision.verdict,
                 _clip(decision.detail), decision.llm_model, decision.prompt_sha),
            )  # fmt: skip
            return int(cursor.lastrowid or 0)

    def usage(self) -> Usage:
        with closing(self._connect()) as conn:
            return usage(conn, self._clock())

    def last_changes(self) -> dict[str, datetime]:
        with closing(self._connect()) as conn:
            return last_changes(conn)

    def last_restart(self) -> datetime | None:
        """Restart terakhir yang diminta autopilot dan diterima (pagar 30 menit)."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT MAX(at) FROM autopilot_decisions WHERE action = 'restart'"
                " AND verdict = 'applied'"
            ).fetchone()
        return None if row is None or row[0] is None else datetime.fromisoformat(str(row[0]))

    def recent(self, limit: int) -> list[dict[str, object]]:
        with closing(self._connect()) as conn:
            return decisions(conn, limit)

    def enable_written_since(self, since: str) -> bool:
        """Operator menulis `autopilot.enabled` dari web (langsung/tertunda) sesudah `since`."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT paths FROM settings_changes WHERE created_at > ? AND kind IN"
                " ('settings_applied', 'settings_staged_applied')",
                (since,),
            ).fetchall()
        return any(ENABLE_PATH in _paths(r[0]) for r in rows)


def _paths(raw: object) -> list[str]:
    try:
        found: object = json.loads(str(raw))
    except ValueError:
        return []
    if not isinstance(found, list):
        return []
    return [str(p) for p in cast("list[object]", found)]


def sync_state(store: AutopilotStore, enabled: bool) -> StateRow:
    """Start daemon: state mengikuti config, tanpa pernah membatalkan `halted`/`off` operator."""
    row = store.state()
    if not enabled:
        if row is not None and row.state == "off" and row.reason == DISABLED:
            return row
        return store.set_state("off", DISABLED)
    if row is None or (row.state == "off" and row.reason == DISABLED):
        return store.set_state("on", ENABLED)
    if row.state != "on" and row.since is not None and store.enable_written_since(row.since):
        return store.set_state("on", ENABLED)
    return row
