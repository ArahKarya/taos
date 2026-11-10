"""Memori built-in (FR-MEM-01, B29): "catatan agent" dan "profil operator" di state.db.

- Entri adalah satu baris teks biasa. Baris baru dan penanda heading dibuang supaya isi memori
  tidak bisa menyamar sebagai bagian prompt sistem.
- Teks yang terlihat seperti rahasia ditolak (aturan #5). Teks dari sumber luar ditandai
  `[external, unverified]` (NFR-10).
- Profil operator hanya berubah lewat usulan agent yang diterima operator.
"""

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from taos.journal import db
from taos.journal.db import transaction
from taos.obs.logging import redact

Kind = Literal["agent_notes", "operator_profile"]
AGENT_NOTES: Kind = "agent_notes"
OPERATOR_PROFILE: Kind = "operator_profile"
LIMITS: dict[Kind, int] = {AGENT_NOTES: 2000, OPERATOR_PROFILE: 1000}
ENTRY_MAX = 300
EXTERNAL_MARK = "[external, unverified] "
_SPACE = re.compile(r"\s+")
_LEADING = re.compile(r"^[#>*\-\s]+")


class MemoryError(ValueError):
    """Penulisan memori ditolak; pesannya aman ditampilkan ke agent."""


@dataclass(frozen=True)
class Proposal:
    id: int
    entry: str
    status: str
    created_at: str


def _now() -> str:
    return datetime.now(UTC).isoformat()


class MemoryStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @classmethod
    def open(cls, state_db: Path) -> "MemoryStore":
        return cls(db.open_database(state_db, "state", check_same_thread=False))

    def close(self) -> None:
        self._conn.close()

    # --- baca ------------------------------------------------------------------------------

    def entries(self, kind: Kind) -> list[str]:
        row = self._conn.execute(
            "SELECT entries FROM memory_notes WHERE kind = ?", (kind,)
        ).fetchone()
        return [str(e) for e in cast("list[object]", json.loads(str(row[0])))] if row else []

    def snapshot(self) -> str:
        """Blok untuk prompt sistem; kosong bila belum ada memori."""
        parts: list[str] = []
        sections: tuple[tuple[Kind, str], ...] = (
            (OPERATOR_PROFILE, "Operator profile"),
            (AGENT_NOTES, "Agent notes"),
        )
        for kind, title in sections:
            entries = self.entries(kind)
            if entries:
                parts.append(f"{title}:\n" + "\n".join(f"  - {e}" for e in entries))
        return "\n".join(parts)

    def pending(self) -> list[Proposal]:
        rows = self._conn.execute(
            "SELECT id, entry, status, created_at FROM memory_proposals"
            " WHERE status = 'pending' ORDER BY id"
        ).fetchall()
        return [Proposal(int(i), str(e), str(s), str(c)) for i, e, s, c in rows]

    # --- tulis (agent: hanya catatan agent) ------------------------------------------------

    def add(self, kind: Kind, text: str, *, external: bool = False) -> str:
        _agent_writable(kind)
        entry = clean_entry(text, external=external)
        self._write(kind, [*self.entries(kind), entry])
        return entry

    def replace(self, kind: Kind, old: str, new: str, *, external: bool = False) -> str:
        _agent_writable(kind)
        entries = self.entries(kind)
        index = _find(entries, old)
        entry = clean_entry(new, external=external)
        self._write(kind, [*entries[:index], entry, *entries[index + 1 :]])
        return entry

    def remove(self, kind: Kind, old: str) -> str:
        _agent_writable(kind)
        entries = self.entries(kind)
        index = _find(entries, old)
        self._write(kind, entries[:index] + entries[index + 1 :])
        return entries[index]

    # --- profil operator -------------------------------------------------------------------

    def propose_profile(self, text: str) -> int:
        entry = clean_entry(text, external=False)
        cursor = self._conn.execute(
            "INSERT INTO memory_proposals (kind, entry, status, created_at)"
            " VALUES ('operator_profile', ?, 'pending', ?)",
            (entry, _now()),
        )
        return int(cursor.lastrowid or 0)

    def accept(self, proposal_id: int) -> str:
        with transaction(self._conn):
            entry = self._decide(proposal_id, "accepted")
            self._write(OPERATOR_PROFILE, [*self.entries(OPERATOR_PROFILE), entry], nested=True)
        return entry

    def reject(self, proposal_id: int) -> str:
        with transaction(self._conn):
            return self._decide(proposal_id, "rejected")

    def remove_profile(self, old: str) -> str:
        """Hanya untuk operator (CLI/Telegram): agent tidak punya jalur ke sini."""
        entries = self.entries(OPERATOR_PROFILE)
        index = _find(entries, old)
        self._write(OPERATOR_PROFILE, entries[:index] + entries[index + 1 :])
        return entries[index]

    def _decide(self, proposal_id: int, status: str) -> str:
        row = self._conn.execute(
            "SELECT entry FROM memory_proposals WHERE id = ? AND status = 'pending'",
            (proposal_id,),
        ).fetchone()
        if row is None:
            raise MemoryError(f"no pending proposal #{proposal_id}")
        self._conn.execute(
            "UPDATE memory_proposals SET status = ?, decided_at = ? WHERE id = ?",
            (status, _now(), proposal_id),
        )
        return str(row[0])

    def _write(self, kind: Kind, entries: list[str], *, nested: bool = False) -> None:
        size = sum(len(e) + 1 for e in entries)
        if size > LIMITS[kind]:
            raise MemoryError(
                f"{kind} would be {size} characters (limit {LIMITS[kind]}); "
                "replace or remove an older entry first"
            )
        sql = (
            "INSERT INTO memory_notes (kind, entries, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT (kind) DO UPDATE SET entries = excluded.entries,"
            " updated_at = excluded.updated_at"
        )
        params = (kind, json.dumps(entries, ensure_ascii=False), _now())
        if nested:
            self._conn.execute(sql, params)
            return
        with transaction(self._conn):
            self._conn.execute(sql, params)


def clean_entry(text: str, *, external: bool) -> str:
    """Satu baris biasa: tanpa baris baru, tanpa penanda heading/kutipan di depan."""
    line = _LEADING.sub("", _SPACE.sub(" ", text).strip())
    if not line:
        raise MemoryError("memory entry is empty")
    if redact(line) != line:
        raise MemoryError("memory entry looks like it contains a secret; it was not saved")
    if external:
        line = EXTERNAL_MARK + line
    if len(line) > ENTRY_MAX:
        raise MemoryError(f"memory entry is {len(line)} characters (max {ENTRY_MAX})")
    return line


def _agent_writable(kind: Kind) -> None:
    if kind != AGENT_NOTES:
        raise MemoryError("the operator profile can only change through propose_profile")


def _find(entries: list[str], needle: str) -> int:
    matches = [i for i, e in enumerate(entries) if needle and needle in e]
    if not matches:
        raise MemoryError(f"memory entry containing {needle!r} not found")
    if len(matches) > 1:
        raise MemoryError(f"{len(matches)} entries contain {needle!r}; be more specific")
    return matches[0]
