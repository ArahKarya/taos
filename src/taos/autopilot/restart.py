"""Satu restart terkendali di akhir siklus: perubahan autopilot berlaku tanpa operator (A1).

`activate` dan `tune` yang mengaktifkan versi menulis berkas strategi yang baru dimuat saat start
(U4b `restart_required`); `pause` berlaku langsung (hook status runner) sehingga tidak memicu ini.
Restart memakai eksekutor web `daemon-restart` yang SAMA (U4a: exit 75, systemd menyalakan lagi,
pemeriksaan `guard.startable`, audit `ui_actions` + `settings_changes`) dengan actor `autopilot`.

Pagar: paling banyak satu per siklus (dipanggil sekali, sesudah semua keputusan tercatat); tidak
saat kill switch/panic aktif atau kesehatan tak terbaca; tidak bila autopilot sudah meminta restart
yang diterapkan < 30 menit lalu (dibaca dari `autopilot_decisions`, jadi bertahan lintas restart);
tidak bila autopilot sudah tidak `on`. Sesudah restart penjadwal tidak menjalankan siklus segera:
slot sudah di-claim di ledger dan `next_run_at` sudah dimajukan satu interval.
"""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from taos.autopilot.executor import AutopilotExecutor, Executed
from taos.autopilot.preconditions import Health
from taos.autopilot.store import AutopilotStore, Decision

_log = logging.getLogger("taos.autopilot")
RESTART = "restart"
WINDOW = timedelta(minutes=30)


@dataclass(frozen=True)
class RestartDeps:
    store: AutopilotStore
    executor: AutopilotExecutor
    health: Callable[[], Health]
    clock: Callable[[], datetime]


def needs_restart(results: Iterable[Executed | None]) -> bool:
    """Ada aksi yang DITERAPKAN dan eksekutornya menyatakan `restart_required`."""
    return any(r is not None and r.verdict == "applied" and r.result.get("restart_required") is True
               for r in results)  # fmt: skip


def restart_once(deps: RestartDeps, cycle: str, why: str) -> str:
    """Satu permintaan restart (atau alasan tidak); selalu tercatat sebagai baris `restart`."""
    blocked = _blocked(deps)
    if blocked is not None:
        deps.store.record(Decision(cycle, RESTART, "skipped", reason=why, detail=blocked))
        return f"restart skipped ({blocked.split(':', 1)[0]})"
    done = deps.executor.restart(f"{cycle}-restart", why)
    deps.store.record(Decision(cycle, RESTART, done.verdict, reason=why, detail=done.detail[:300]))
    if done.verdict == "applied":
        _log.warning("autopilot requested a daemon restart: %s", why)
        return "daemon restart requested to apply the changes (systemd restarts it)"
    return f"restart {done.verdict} ({done.detail.split(': ', 1)[-1][:80]})"


def _blocked(deps: RestartDeps) -> str | None:
    state = deps.store.state()
    if state is None or state.state != "on":
        return "autopilot_off: autopilot was turned off during the cycle"
    try:
        health = deps.health()
    except Exception as exc:  # fakta kill switch tak terbaca = jangan restart (fail-closed)
        _log.exception("autopilot health probe failed before the restart")
        return f"health_unknown: {type(exc).__name__}"
    if health.kill_scopes:
        return f"kill_switch: kill switch/panic active ({', '.join(health.kill_scopes)})"
    last = deps.store.last_restart()
    if last is not None and deps.clock() - last < WINDOW:
        return f"cooldown: autopilot already restarted the daemon at {last.isoformat()}"
    return None
