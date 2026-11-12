"""Tabel `ui_actions` (state.db): idempotensi dan jejak audit aksi web. Ditulis daemon saja."""

import json
import secrets
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from taos.journal import db
from taos.journal.db import transaction

MAX_DETAIL = 300
MAX_RESULT = 16 * 1024
# Penolakan yang dicatat lewat `ui.refusal` (dashboard): paling banyak sekian per jam per profil.
MAX_REFUSALS_PER_HOUR = 120


@dataclass(frozen=True)
class Who:
    login: str | None
    node: str | None
    node_id: str | None
    peer: str | None


@dataclass(frozen=True)
class Outcome:
    status: Literal["done", "accepted", "refused", "failed"]
    result_code: str
    result: dict[str, object]
    detail: str | None = None


@dataclass(frozen=True)
class Begun:
    kind: Literal["new", "replay", "conflict", "in_progress"]
    action_id: str
    outcome: Outcome | None = None


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ActionStore:
    def __init__(self, state_db: Path, *, clock: Callable[[], datetime] = _utcnow) -> None:
        self._path = state_db
        self._clock = clock
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        return db.open_database(self._path, "state")

    def begin(self, action: str, who: Who, key: str, fingerprint: str) -> Begun:
        """Satu kunci idempotensi per login: baru, ulangan (hasil lama), bentrok, atau berjalan."""
        with self._lock, closing(self._connect()) as conn, transaction(conn):
            row = conn.execute(
                "SELECT id, action, fingerprint, status, result_code, result, detail"
                " FROM ui_actions WHERE login IS ? AND idem_key = ?",
                (who.login, key),
            ).fetchone()
            if row is not None:
                return _existing(row, action, fingerprint)
            action_id = new_id("a")
            conn.execute(
                "INSERT INTO ui_actions (id, action, login, node, node_id, peer, idem_key,"
                " fingerprint, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                (action_id, action, who.login, who.node, who.node_id, who.peer, key, fingerprint,
                 self._clock().isoformat()),
            )  # fmt: skip
        return Begun("new", action_id)

    def recover(self) -> int:
        """Start daemon: aksi yang masih `pending` (daemon mati di tengah) = gagal, bukan abadi."""
        with self._lock, closing(self._connect()) as conn, transaction(conn):
            cursor = conn.execute(
                "UPDATE ui_actions SET status = 'failed', result_code = 'interrupted',"
                " finished_at = ? WHERE status = 'pending'",
                (self._clock().isoformat(),),
            )
            return cursor.rowcount

    def finish(self, action_id: str, outcome: Outcome) -> None:
        with closing(self._connect()) as conn, transaction(conn):
            conn.execute(
                "UPDATE ui_actions SET status = ?, result_code = ?, result = ?, detail = ?,"
                " finished_at = ? WHERE id = ?",
                (outcome.status, outcome.result_code, _result_json(outcome.result),
                 _clip(outcome.detail), self._clock().isoformat(), action_id),
            )  # fmt: skip

    def refusal(self, action: str, who: Who, result_code: str, detail: str | None) -> str | None:
        """Penolakan yang tidak sampai ke eksekutor. None = batas per jam habis (hanya log)."""
        now = self._clock()
        with self._lock, closing(self._connect()) as conn, transaction(conn):
            count = conn.execute(
                "SELECT COUNT(*) FROM ui_actions WHERE idem_key IS NULL AND created_at >= ?",
                ((now - timedelta(hours=1)).isoformat(),),
            ).fetchone()[0]
            if int(count) >= MAX_REFUSALS_PER_HOUR:
                return None
            action_id = new_id("a")
            conn.execute(
                "INSERT INTO ui_actions (id, action, login, node, node_id, peer, status,"
                " result_code, detail, created_at, finished_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'refused', ?, ?, ?, ?)",
                (action_id, action[:64], who.login, who.node, who.node_id, who.peer,
                 result_code[:64], _clip(detail), now.isoformat(), now.isoformat()),
            )  # fmt: skip
        return action_id

    def latest(self, action: str, strategy: str) -> tuple[str, str] | None:
        """(created_at, result_code) aksi `action` terakhir yang berhasil untuk strategi ini."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT created_at, result_code FROM ui_actions WHERE action = ?"
                " AND status = 'done' AND json_extract(result, '$.strategy') = ?"
                " ORDER BY created_at DESC LIMIT 1",
                (action, strategy),
            ).fetchone()
        return (str(row[0]), str(row[1])) if row else None


def _existing(row: tuple[Any, ...], action: str, fingerprint: str) -> Begun:
    action_id, stored_action, stored_print, status = row[0], row[1], row[2], row[3]
    if stored_action != action or stored_print != fingerprint:
        return Begun("conflict", str(action_id))
    if status == "pending":
        return Begun("in_progress", str(action_id))
    loaded: object = json.loads(row[5]) if row[5] else {}
    result = cast("dict[str, object]", loaded) if isinstance(loaded, dict) else {}
    outcome = Outcome(status, str(row[4] or ""), result, row[6])
    return Begun("replay", str(action_id), outcome)


def _result_json(result: dict[str, object]) -> str:
    text = json.dumps(result, default=str, separators=(",", ":"))
    return text if len(text) <= MAX_RESULT else json.dumps({"truncated": True})


def _clip(text: str | None) -> str | None:
    return None if text is None else text[:MAX_DETAIL]
