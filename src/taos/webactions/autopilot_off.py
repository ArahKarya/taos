"""Aksi web `autopilot-off` (A1 §5, B66): operator mematikan autopilot SEKETIKA.

Hanya menulis `autopilot_state = off` (state.db) + satu baris keputusan; tidak menyentuh config.
Siklus yang sedang berjalan membaca state ulang sebelum setiap aksi, jadi sisa aksinya batal.
Menyalakan lagi: operator menulis `autopilot.enabled` (U4a, pelonggaran = ditunda di live) lalu
restart. Konfirmasi ketik nama profil, batas laju `control`, audit `ui_actions` seperti aksi U3.
"""

from datetime import datetime

from taos.autopilot.store import AutopilotStore, Decision
from taos.autopilot.view import zulu
from taos.config.profile import ProfilePaths
from taos.webactions.service import Context, Executor
from taos.webactions.store import Outcome


class AutopilotOffActions:
    def __init__(self, paths: ProfilePaths) -> None:
        self._store = AutopilotStore(paths.state_db, paths.name)

    def executors(self) -> dict[str, Executor]:
        return {"autopilot-off": self.off}

    def off(self, _params: dict[str, object], ctx: Context) -> Outcome:
        before = self._store.state()
        previous = before.state if before is not None else "off"
        reason = f"turned off from the web by {ctx.identity.login}"
        row = self._store.set_state("off", reason)
        self._store.record(Decision(f"web-{ctx.action_id}", "off", "applied",
                                    detail=f"{previous} -> off: {reason}"))  # fmt: skip
        code = "already_off" if previous == "off" else "turned_off"
        since = zulu(datetime.fromisoformat(row.since)) if row.since else None
        result: dict[str, object] = {"state": row.state, "previous": previous,
                                     "since": since, "reason": row.reason}  # fmt: skip
        return Outcome("done", code, result)
