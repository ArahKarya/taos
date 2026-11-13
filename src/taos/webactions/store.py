"""Tabel `ui_actions` (state.db): idempotensi dan jejak audit aksi web. Ditulis daemon saja."""

import hashlib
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
# Penolakan yang dicatat per jam per (origin, peer, login) sebelum diringkas jadi satu baris.
REFUSAL_BUDGET = {"dashboard": 30, "daemon": 120}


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

    def begin(
        self,
        action: str,
        who: Who,
        key: str,
        fingerprint: str,
        *,
        source: Literal["web", "autopilot"] = "web",
    ) -> Begun:
        """Satu kunci idempotensi per login: baru, ulangan (hasil lama), bentrok, atau berjalan.
        `source` (A1/B66): `autopilot` untuk aksi yang dijalankan autopilot lewat eksekutor web."""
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
                " fingerprint, status, created_at, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (action_id, action, who.login, who.node, who.node_id, who.peer, key, fingerprint,
                 self._clock().isoformat(), source),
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

    def refusal(
        self,
        action: str,
        who: Who,
        result_code: str,
        detail: str | None,
        *,
        origin: Literal["dashboard", "daemon"] = "dashboard",
    ) -> str:
        """Penolakan yang tidak sampai ke eksekutor (review M3).

        Anggaran per (origin, peer, login) per jam: banjir dari satu peer tidak menghabiskan
        jatah peer lain, dan penolakan yang diputuskan daemon tidak pernah tersingkir oleh banjir
        `ui.refusal` dari dashboard. Lewat anggaran: satu baris agregat per kunci per jam
        ("suppressed N refusals from ...") diperbarui, tidak pernah dibuang diam-diam."""
        now = self._clock()
        key = (origin, who.peer or "", who.login or "")
        with self._lock, closing(self._connect()) as conn, transaction(conn):
            count = conn.execute(
                "SELECT COUNT(*) FROM ui_actions WHERE idem_key IS NULL AND origin = ?"
                " AND COALESCE(peer, '') = ? AND COALESCE(login, '') = ? AND suppressed = 0"
                " AND created_at >= ?",
                (*key, (now - timedelta(hours=1)).isoformat()),
            ).fetchone()[0]
            if int(count) >= REFUSAL_BUDGET[origin]:
                return _suppress(conn, key, who, now)
            action_id = new_id("a")
            conn.execute(
                "INSERT INTO ui_actions (id, action, login, node, node_id, peer, status,"
                " result_code, detail, origin, created_at, finished_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'refused', ?, ?, ?, ?, ?)",
                (action_id, action[:64], who.login, who.node, who.node_id, who.peer,
                 result_code[:64], _clip(detail), origin, now.isoformat(), now.isoformat()),
            )  # fmt: skip
        return action_id

    def latest(self, action: str, strategy: str) -> tuple[str, dict[str, object]] | None:
        """(created_at, result) aksi `action` terakhir yang berhasil untuk strategi ini."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT created_at, result FROM ui_actions WHERE action = ?"
                " AND status = 'done' AND json_extract(result, '$.strategy') = ?"
                " ORDER BY created_at DESC LIMIT 1",
                (action, strategy),
            ).fetchone()
        if row is None:
            return None
        loaded: object = json.loads(row[1]) if row[1] else {}
        return str(row[0]), cast("dict[str, object]", loaded) if isinstance(loaded, dict) else {}


def _suppress(conn: sqlite3.Connection, key: tuple[str, str, str], who: Who, now: datetime) -> str:
    """Satu baris agregat per kunci per jam; jumlahnya naik di tiap penolakan berikut."""
    bucket = now.strftime("%Y%m%d%H")
    action_id = "s-" + hashlib.sha256("|".join((*key, bucket)).encode()).hexdigest()[:16]
    stamp = now.isoformat()
    conn.execute(
        "INSERT INTO ui_actions (id, action, login, node, node_id, peer, status, result_code,"
        " origin, suppressed, detail, created_at, finished_at)"
        " VALUES (?, '-', ?, ?, ?, ?, 'refused', 'refusals_suppressed', ?, 1, ?, ?, ?)"
        " ON CONFLICT (id) DO UPDATE SET suppressed = suppressed + 1, finished_at = ?,"
        " detail = 'suppressed ' || (suppressed + 1) || ' refusals from ' || ?",
        (action_id, who.login, who.node, who.node_id, who.peer, key[0],
         f"suppressed 1 refusals from {_source(who)}", stamp, stamp, stamp, _source(who)),
    )  # fmt: skip
    return action_id


def _source(who: Who) -> str:
    return f"peer {who.peer or '-'} (login {who.login or '-'})"[:200]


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
