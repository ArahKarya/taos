"""Status kill switch dari `kill_switch_events` di trades.db (PRD 8.3).

Event bersifat append-only; status saat ini adalah event terakhir per (scope, venue). Kill switch
otomatis hanya bisa dimatikan oleh operator: `deactivate` mewajibkan `actor` operator.
"""

import sqlite3
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, cast

from taos.risk.snapshot import KillMode, KillState

Scope = Literal["global", "venue"]
OPERATOR_PREFIX = "operator"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class KillSwitchStore:
    def __init__(
        self, connection: sqlite3.Connection, *, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        self._conn = connection
        self._clock = clock

    def state(self) -> KillState:
        rows = self._conn.execute(
            "SELECT scope, venue, mode, action FROM kill_switch_events AS e"
            " WHERE rowid = (SELECT MAX(rowid) FROM kill_switch_events AS l"
            "  WHERE l.scope = e.scope AND COALESCE(l.venue, '') = COALESCE(e.venue, ''))"
        ).fetchall()
        global_mode: KillMode | None = None
        venues: dict[str, KillMode] = {}
        for scope, venue, mode, action in rows:
            if action != "on":
                continue
            if scope == "global":
                global_mode = _stronger(global_mode, cast("KillMode", mode))
            else:
                venues[str(venue)] = cast("KillMode", mode)
        return KillState(global_mode=global_mode, venues=venues)

    def activate(
        self,
        *,
        mode: KillMode,
        trigger: str,
        actor: str,
        venue: str | None = None,
    ) -> None:
        current = self.state()
        scoped = current.global_mode if venue is None else current.venues.get(venue)
        if scoped == "panic" and mode == "kill":
            # Kill tidak boleh menurunkan panic yang sedang ditegakkan (review silang B15).
            return
        self._record(venue, mode, "on", trigger, actor)

    def deactivate(self, *, actor: str, venue: str | None = None) -> None:
        if not actor.startswith(OPERATOR_PREFIX):
            # Agent, strategi, dan proses otomatis tidak boleh mematikan kill switch.
            raise PermissionError("only the operator can turn the kill switch off")
        current = self.state()
        mode = current.global_mode if venue is None else current.venues.get(venue)
        self._record(venue, mode or "kill", "off", "operator", actor)

    def _record(
        self, venue: str | None, mode: KillMode, action: str, trigger: str, actor: str
    ) -> None:
        scope: Scope = "global" if venue is None else "venue"
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "INSERT INTO kill_switch_events"
                " (id, scope, venue, mode, action, trigger, actor, at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex,
                    scope,
                    venue,
                    mode,
                    action,
                    trigger,
                    actor,
                    self._clock().isoformat(),
                ),
            )
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")


def _stronger(current: KillMode | None, new: KillMode) -> KillMode:
    return "panic" if "panic" in {current, new} else "kill"
