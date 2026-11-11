"""Penyimpanan event terklasifikasi (B52) dan percobaan klasifikasi di state.db (migrasi 0011)."""

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, cast

from taos.journal.db import transaction
from taos.journal.decimal_codec import from_db, to_db
from taos.skills.events import Bias, Classification, EventView

SOURCE_TEXT = 200  # judul/URL asal dipotong: provenance, bukan isi


@dataclass(frozen=True)
class SourceRef:
    id: str
    channel: str
    url: str | None
    title: str | None

    def as_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "channel": self.channel,
            "url": (self.url or "")[:SOURCE_TEXT] or None,
            "title": (self.title or "")[:SOURCE_TEXT] or None,
        }


AttemptOutcome = Literal["started", "ok", "rejected", "empty", "failed"]


@dataclass(frozen=True)
class EventKey:
    """Event milik satu strategi + simbol + versi spesifikasi sumber (sidik jari)."""

    strategy: str
    symbol: str
    spec_hash: str


@dataclass(frozen=True)
class EventRecord:
    key: EventKey
    strategy_id: str
    classification: Classification
    sources: tuple[SourceRef, ...]
    model: str
    cost_usd: Decimal
    classified_at: datetime


class EventStore:
    def __init__(self, conn: sqlite3.Connection, lock: "threading.Lock | None" = None) -> None:
        self._conn = conn
        self._lock = lock or threading.Lock()

    def save(self, record: EventRecord) -> EventView:
        event_id = uuid.uuid4().hex
        result, key = record.classification, record.key
        cited = [s.as_json() for s in record.sources if s.id in result.source_ids]
        with self._lock, transaction(self._conn):
            self._conn.execute(
                "INSERT INTO signal_events (id, strategy, strategy_id, symbol, spec_hash, bias,"
                " confidence, source_ids, sources, model, cost_usd, classified_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id, key.strategy, record.strategy_id, key.symbol, key.spec_hash,
                    result.bias, to_db(result.confidence), json.dumps(list(result.source_ids)),
                    json.dumps(cited, ensure_ascii=False), record.model, to_db(record.cost_usd),
                    record.classified_at.isoformat(), result.expires_at.isoformat(),
                ),
            )  # fmt: skip
        return EventView(event_id, result.bias, result.confidence, record.classified_at,
                         result.expires_at, result.source_ids)  # fmt: skip

    def latest(self, key: EventKey) -> EventView | None:
        """Event terbaru untuk versi spesifikasi ini; event dari spesifikasi lain diabaikan."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id, bias, confidence, classified_at, expires_at, source_ids"
                " FROM signal_events WHERE strategy = ? AND symbol = ? AND spec_hash = ?"
                " ORDER BY classified_at DESC, rowid DESC LIMIT 1",
                (key.strategy, key.symbol, key.spec_hash),
            ).fetchone()
        if row is None:
            return None
        ids = cast("list[str]", json.loads(row[5]))
        return EventView(
            str(row[0]), cast("Bias", row[1]), from_db(row[2]),
            datetime.fromisoformat(row[3]), datetime.fromisoformat(row[4]), tuple(ids),
        )  # fmt: skip

    def start_attempt(self, key: EventKey, at: datetime) -> str:
        """Dicatat SEBELUM model dipanggil: crash di tengah panggilan tetap menahan jeda."""
        attempt_id = uuid.uuid4().hex
        with self._lock, transaction(self._conn):
            self._conn.execute(
                "INSERT INTO signal_event_attempts (id, strategy, symbol, spec_hash,"
                " attempted_at, outcome) VALUES (?, ?, ?, ?, ?, 'started')",
                (attempt_id, key.strategy, key.symbol, key.spec_hash, at.isoformat()),
            )
        return attempt_id

    def finish_attempt(self, attempt_id: str, outcome: AttemptOutcome) -> None:
        with self._lock, transaction(self._conn):
            self._conn.execute(
                "UPDATE signal_event_attempts SET outcome = ? WHERE id = ?", (outcome, attempt_id)
            )

    def last_attempt(self, key: EventKey) -> datetime | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(attempted_at) FROM signal_event_attempts"
                " WHERE strategy = ? AND symbol = ? AND spec_hash = ?",
                (key.strategy, key.symbol, key.spec_hash),
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None
