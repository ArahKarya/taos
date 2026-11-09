"""Metode RPC di daemon (F4-1). Juga dipakai langsung oleh gateway (F4-3) di proses yang sama.

Hanya baca dan kendali darurat. Tidak ada metode yang mengubah batas risiko, allowlist, config,
atau kunci (aturan #2). `kill`/`panic` ditegakkan seketika di sini, tanpa antrian agent (FR-GW-04).
"""

import dataclasses
import os
import time
from collections.abc import Callable

from taos.oms.panic import enforce, open_positions
from taos.oms.reconcile import reconcile
from taos.operator import OPERATOR_ACTOR, position_rows, resume_in, status_from
from taos.risk.snapshot import KillMode
from taos.runtime import TradingRuntime

METHODS = ("status", "positions", "pnl", "kill", "panic", "resume", "reconcile")
Handler = Callable[[dict[str, object]], object]


class DaemonControl:
    def __init__(self, runtime: TradingRuntime, *, actor: str = OPERATOR_ACTOR) -> None:
        self._runtime = runtime
        self._actor = actor
        self._started = time.monotonic()

    def handlers(self) -> dict[str, Handler]:
        return {name: getattr(self, name) for name in METHODS}

    # --- baca ------------------------------------------------------------------------------

    def status(self, _params: dict[str, object]) -> dict[str, object]:
        runtime = self._runtime
        with runtime.oms.lock:
            state = status_from(runtime.connection, pid=os.getpid())
        result = dataclasses.asdict(state)
        result["via_daemon"] = True
        result["daemon"] = {
            "mode": runtime.config.mode,
            "venue": runtime.venue.name,
            "uptime_s": int(time.monotonic() - self._started),
            "loops": {
                "sync": runtime.syncer.alive(),
                "reconcile": runtime.reconciler.alive(),
            },
        }
        return result

    def positions(self, _params: dict[str, object]) -> dict[str, object]:
        with self._runtime.oms.lock:
            return {"positions": position_rows(self._runtime.oms.journal)}

    def pnl(self, _params: dict[str, object]) -> dict[str, object]:
        oms = self._runtime.oms
        with oms.lock:
            row = oms.journal.connection.execute(
                "SELECT equity, at FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
            ).fetchone()
            realized = oms.journal.realized_total(oms.venue.name)
        return {
            "realized_total": realized,
            "equity": str(row[0]) if row else None,
            "equity_at": str(row[1]) if row else None,
        }

    # --- kendali darurat -------------------------------------------------------------------

    def kill(self, params: dict[str, object]) -> dict[str, object]:
        return self._switch("kill", _venue(params))

    def panic(self, params: dict[str, object]) -> dict[str, object]:
        result = self._switch("panic", _venue(params))
        result["remaining_positions"] = open_positions(self._runtime.oms)
        return result

    def resume(self, params: dict[str, object]) -> dict[str, object]:
        oms = self._runtime.oms
        with oms.lock:
            resume_in(oms.killswitch, _venue(params), actor=self._actor)
            state = oms.killswitch.state()
        return {"global_mode": state.global_mode, "venue_modes": dict(state.venues)}

    def reconcile(self, _params: dict[str, object]) -> dict[str, object]:
        return {"status": reconcile(self._runtime.oms)}

    def _switch(self, mode: KillMode, venue: str | None) -> dict[str, object]:
        oms = self._runtime.oms
        with oms.lock:
            state = oms.killswitch.state()
            current = state.global_mode if venue is None else state.venues.get(venue)
            if current != mode:  # CLI sudah mencatat di DB; jangan gandakan event
                oms.killswitch.activate(
                    mode=mode, trigger="operator", actor=self._actor, venue=venue
                )
            done = enforce(oms)
        return {"mode": done.mode, "cancelled": done.cancelled, "closed": done.closed}


def daemon_handlers(runtime: TradingRuntime) -> dict[str, Handler]:
    return DaemonControl(runtime).handlers()


def _venue(params: dict[str, object]) -> str | None:
    venue = params.get("venue")
    if venue is None:
        return None
    if not isinstance(venue, str) or not venue:
        raise ValueError("venue must be a non-empty string")
    return venue
