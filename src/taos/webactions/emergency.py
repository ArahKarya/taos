"""Kill / panic / resume dari web: jalur PERSIS sama dengan RPC daemon dan Telegram.

`DaemonControl` (kill switch di DB + `enforce` di bawah lock OMS; resume lewat `resume_in`),
dengan actor `operator:web:<login>`. Aturan loss limit (R15/R16) tidak disalin: `resume_in` dan
`enforce_loss_limits` yang sama berlaku, sehingga web dan CLI tidak mungkin berbeda.
"""

import sqlite3
from collections.abc import Callable
from typing import Any, cast

from taos.config.schema import TaosConfig
from taos.rpc.handlers import DaemonControl
from taos.runtime import TradingRuntime
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome

LOSS_TRIGGERS = frozenset({"R15", "R16"})


class EmergencyActions:
    def __init__(
        self,
        runtime: TradingRuntime,
        config: TaosConfig,
        *,
        interrupt: Callable[[str], None] | None = None,
    ) -> None:
        self._runtime = runtime
        self._config = config
        self._interrupt = interrupt

    def executors(self) -> dict[str, Executor]:
        return {"kill": self.kill, "panic": self.panic, "resume": self.resume}

    def _control(self, ctx: Context) -> DaemonControl:
        return DaemonControl(self._runtime, actor=ctx.actor)

    def _venue(self, params: dict[str, object]) -> dict[str, object]:
        venue = params.get("venue")
        if venue is None:
            return {}
        if venue not in self._config.venues:
            raise Refused("unknown_venue", f"unknown venue {venue!r}")
        return {"venue": venue}

    def kill(self, params: dict[str, object], ctx: Context) -> Outcome:
        scoped = self._venue(params)
        if self._interrupt is not None:
            self._interrupt("kill switch")  # sama dengan /kill Telegram
        done = cast("dict[str, Any]", self._control(ctx).kill(scoped))
        return Outcome("done", "kill_on", {**_scope(scoped), "cancelled": int(done["cancelled"])})

    def panic(self, params: dict[str, object], ctx: Context) -> Outcome:
        scoped = self._venue(params)
        if self._interrupt is not None:
            self._interrupt("panic")
        done = cast("dict[str, Any]", self._control(ctx).panic(scoped))
        result = {
            **_scope(scoped), "cancelled": int(done["cancelled"]), "closed": int(done["closed"]),
            "remaining_positions": int(done["remaining_positions"]),
        }  # fmt: skip
        return Outcome("done", "panic_on", result)

    def resume(self, params: dict[str, object], ctx: Context) -> Outcome:
        scoped = self._venue(params)
        oms = self._runtime.oms
        with oms.lock:
            before = oms.killswitch.state()
            tripped = _loss_limit_trip(oms.journal.connection, scoped.get("venue"))
        previous = {"global": before.global_mode, "venues": dict(before.venues)}
        venue = scoped.get("venue")
        active = before.venues.get(str(venue)) if venue else (before.global_mode or before.venues)
        state = cast("dict[str, Any]", self._control(ctx).resume(scoped))
        result = {
            **_scope(scoped), "previous": previous, "loss_limit_trip": tripped,
            "still_active": {"global": state["global_mode"], "venues": state["venue_modes"]},
        }  # fmt: skip
        return Outcome("done", "resumed" if active else "nothing_to_resume", result, ctx.reason)


def _scope(scoped: dict[str, object]) -> dict[str, object]:
    venue = scoped.get("venue")
    return {"scope": "venue" if venue else "global", "venue": venue}


def _loss_limit_trip(conn: sqlite3.Connection, venue: object) -> bool:
    """Kill yang akan dimatikan dipicu R15/R16? Hanya informasi untuk UI; aturannya tetap milik
    `resume_in` + `enforce_loss_limits`. R15/R16 selalu memasang kill GLOBAL."""
    if venue is not None:
        return False
    row = conn.execute(
        "SELECT action, trigger FROM kill_switch_events WHERE scope = 'global'"
        " ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    return row is not None and row[0] == "on" and row[1] in LOSS_TRIGGERS


__all__ = ["LOSS_TRIGGERS", "EmergencyActions"]
