"""Tabel `promotion_events` (state.db, migrasi 0017): jejak promosi/demosi mode (U5, B63).

Append-only. Status stage tidak disimpan di baris `staged`, tetapi diturunkan dari kejadian
sesudahnya (`applied`/`cancelled` dengan `stage_id` yang sama) dan jam: kedaluwarsa tidak butuh
pekerja latar.
"""

import json
import secrets
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from taos.config.profile import ProfilePaths
from taos.journal import db
from taos.journal.db import transaction

MAX_DETAIL = 500
Event = Literal["staged", "cancelled", "applied", "demoted", "refused", "failed"]
FINISHING: frozenset[str] = frozenset({"applied", "cancelled"})


@dataclass(frozen=True)
class PromotionEvent:
    event: Event
    from_mode: str | None
    to_mode: str | None
    actor: str
    source: Literal["web", "cli"]
    login: str | None = None
    action_id: str | None = None
    code: str | None = None
    detail: str | None = None
    stage_id: str | None = None
    failed: Sequence[str] = ()
    params: dict[str, object] = field(default_factory=dict[str, object])
    not_before: datetime | None = None
    expires_at: datetime | None = None
    backup: str | None = None


@dataclass(frozen=True)
class Stage:
    id: str
    from_mode: str
    to_mode: str
    staged_by: str | None
    created_at: datetime
    not_before: datetime
    expires_at: datetime
    params: dict[str, object]
    finished: str | None  # event yang menutupnya, None = masih terbuka

    def state(self, now: datetime) -> str:
        if self.finished is not None:
            return self.finished
        if now >= self.expires_at:
            return "expired"
        return "cooling_off" if now < self.not_before else "ready"

    def is_open(self, now: datetime) -> bool:
        return self.state(now) in {"cooling_off", "ready"}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


class PromotionJournal:
    def __init__(self, state_db: Path, *, clock: Callable[[], datetime] = _utcnow) -> None:
        self._path = state_db
        self._clock = clock

    def record(self, item: PromotionEvent) -> str:
        prefix = "ps" if item.event == "staged" else "pe"
        event_id = f"{prefix}-{secrets.token_hex(8)}"
        stage = event_id if item.event == "staged" else item.stage_id
        detail = None if item.detail is None else item.detail[:MAX_DETAIL]
        with closing(db.open_database(self._path, "state")) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO promotion_events (id, event, from_mode, to_mode, stage_id, actor,"
                " source, login, action_id, code, detail, failed, params, not_before, expires_at,"
                " backup, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, item.event, item.from_mode, item.to_mode, stage, item.actor[:200],
                 item.source, item.login, item.action_id, item.code, detail,
                 json.dumps(list(item.failed)), json.dumps(item.params, sort_keys=True),
                 _iso(item.not_before), _iso(item.expires_at), item.backup,
                 _iso(self._clock())),
            )  # fmt: skip
        return event_id

    def stage(self, stage_id: str) -> Stage | None:
        with closing(db.open_database(self._path, "state")) as conn:
            row = conn.execute(
                "SELECT s.id, s.from_mode, s.to_mode, s.login, s.at, s.not_before, s.expires_at,"
                " s.params, (SELECT e.event FROM promotion_events e WHERE e.stage_id = s.id"
                "  AND e.event IN ('applied', 'cancelled') ORDER BY e.at LIMIT 1)"
                " FROM promotion_events s WHERE s.id = ? AND s.event = 'staged'",
                (stage_id,),
            ).fetchone()
        return None if row is None else _stage(row)

    def open_stage(self) -> Stage | None:
        """Stage terbaru yang belum ditutup dan belum kedaluwarsa (paling banyak satu)."""
        now = self._clock()
        with closing(db.open_database(self._path, "state")) as conn:
            rows = conn.execute(
                "SELECT id FROM promotion_events WHERE event = 'staged' ORDER BY at DESC LIMIT 5"
            ).fetchall()
        for (stage_id,) in rows:
            found = self.stage(str(stage_id))
            if found is not None and found.is_open(now):
                return found
        return None


def _stage(row: tuple[object, ...]) -> Stage:
    sid, from_mode, to_mode, login, at, not_before, expires_at, params, finished = row
    loaded: object = json.loads(str(params)) if params else {}
    return Stage(
        str(sid), str(from_mode), str(to_mode), None if login is None else str(login),
        datetime.fromisoformat(str(at)), datetime.fromisoformat(str(not_before)),
        datetime.fromisoformat(str(expires_at)),
        dict(loaded) if isinstance(loaded, dict) else {},  # pyright: ignore[reportUnknownArgumentType]
        None if finished is None else str(finished),
    )  # fmt: skip


def record_cli_apply(
    paths: ProfilePaths, from_mode: str, to_mode: str, backup: str, at: datetime
) -> str:
    """`taos profile promote --yes` yang diterapkan (U5): sumber `cli`, actor `operator:cli`."""
    journal = PromotionJournal(paths.state_db, clock=lambda: at)
    return journal.record(PromotionEvent("applied", from_mode, to_mode, "operator:cli", "cli",
                                         code="applied", backup=backup))  # fmt: skip
