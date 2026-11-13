"""Aksi web `autopilot-run-now` (A1 §5.3): operator meminta satu siklus autopilot SEKARANG.

Hanya memajukan `scheduler_jobs.next_run_at` job `autopilot` (+ baris sistem `run_now`); tidak
memanggil LLM dan tidak mengeksekusi apa pun. Penjadwal daemon menjalankan siklus dengan semua
pagarnya. Body tanpa parameter: tidak ada jalan menyentuh batas, config, atau state autopilot.
Ditolak (409) dengan kode `autopilot_not_on`, `not_scheduled`, `cycle_running`, atau `too_soon`.
Konfirmasi ketik nama profil, batas laju `control`, audit `ui_actions` seperti `autopilot-off`.
"""

from taos.autopilot.store import AutopilotStore, configured_gap
from taos.autopilot.view import zulu
from taos.config.profile import ProfilePaths
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome


class AutopilotRunNowActions:
    def __init__(self, paths: ProfilePaths) -> None:
        self._store = AutopilotStore(paths.state_db, paths.name)
        self._config = paths.config

    def executors(self) -> dict[str, Executor]:
        return {"autopilot-run-now": self.run_now}

    def run_now(self, _params: dict[str, object], ctx: Context) -> Outcome:
        found = self._store.run_now(f"web-{ctx.action_id}", f"the web by {ctx.identity.login}",
                                    gap=configured_gap(self._config))  # fmt: skip
        if not found.ok:
            raise Refused(found.code, found.detail)
        at = zulu(found.at) if found.at is not None else None
        return Outcome("done", found.code, {"next_cycle_at": at})
