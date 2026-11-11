"""Penyimpanan event terklasifikasi (B52) di `signal_events` state.db (migrasi 0011)."""

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import cast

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


@dataclass(frozen=True)
class EventRecord:
    strategy: str
    strategy_id: str
    symbol: str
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
        result = record.classification
        cited = [s.as_json() for s in record.sources if s.id in result.source_ids]
        with self._lock, transaction(self._conn):
            self._conn.execute(
                "INSERT INTO signal_events (id, strategy, strategy_id, symbol, bias, confidence,"
                " source_ids, sources, model, cost_usd, classified_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id, record.strategy, record.strategy_id, record.symbol, result.bias,
                    to_db(result.confidence), json.dumps(list(result.source_ids)),
                    json.dumps(cited, ensure_ascii=False), record.model, to_db(record.cost_usd),
                    record.classified_at.isoformat(), result.expires_at.isoformat(),
                ),
            )  # fmt: skip
        return EventView(event_id, result.bias, result.confidence, record.classified_at,
                         result.expires_at, result.source_ids)  # fmt: skip

    def latest(self, strategy: str, symbol: str) -> EventView | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, bias, confidence, classified_at, expires_at, source_ids"
                " FROM signal_events WHERE strategy = ? AND symbol = ?"
                " ORDER BY classified_at DESC, rowid DESC LIMIT 1",
                (strategy, symbol),
            ).fetchone()
        if row is None:
            return None
        ids = cast("list[str]", json.loads(row[5]))
        return EventView(
            str(row[0]), cast("Bias", row[1]), from_db(row[2]),
            datetime.fromisoformat(row[3]), datetime.fromisoformat(row[4]), tuple(ids),
        )  # fmt: skip
