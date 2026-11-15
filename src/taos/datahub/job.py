"""Job daemon Data Hub: segarkan hub tiap 15 menit di PROSES ANAK berprioritas rendah.

Kenapa proses anak (bukan thread di daemon): parsing CSV jutaan baris dan DuckDB akan berebut GIL
dengan loop trading dan stop guardian, dan backfill awal bisa berjalan berjam-jam. Anak
`taos data backfill` berjalan `nice 10`, dengan batas CPU/heap (`webactions.child_limits`), anggaran
13 menit per run (resumable: run berikutnya melanjutkan), satu penulis lewat file lock, dan hanya
membawa env minimal (tanpa rahasia). Kemajuan dibaca dari stdout anak (JSON per baris), divalidasi
ketat, lalu masuk cincin aktivitas hanya sebagai kode/angka. Kegagalan job tidak pernah menyentuh
trading: scheduler mencatatnya di ledger.
"""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, cast

from taos.config.profile import ProfilePaths, taos_home
from taos.config.schema import TaosConfig
from taos.datahub.targets import targets_for_config
from taos.obs import activity
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job

_log = logging.getLogger("taos.datahub")
JOB_NAME = "data-hub"
CRON = "*/15 * * * *"
BUDGET_MINUTES = 13  # < jarak antar-run; run berikutnya melanjutkan
WALL_LIMIT_S = 16 * 60
CPU_LIMIT_S = 900
MEMORY_LIMIT = 1536 * 1024 * 1024
NICE = 10
EXIT_OK, EXIT_SERIES_ERRORS, EXIT_BUSY, EXIT_COOLDOWN = 0, 1, 3, 4
_KINDS = frozenset({"month", "series"})
_KEYS = frozenset({"kind", "symbol", "timeframe", "month", "status", "rows", "error"})
MAX_ROWS = 10**9
MAX_LINE = 4096  # baris kemajuan nyata < 300 byte; yang lebih panjang dibuang
KILL_GRACE_S = 10.0


class Lines(Protocol):
    def readline(self, size: int = -1, /) -> str: ...


class Child(Protocol):
    pid: int

    @property
    def stdout(self) -> Lines | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def poll(self) -> int | None: ...


type Spawn = Callable[[Sequence[str], Mapping[str, str]], Child]


def spawn_child(argv: Sequence[str], env: Mapping[str, str]) -> Child:
    limits = [str(CPU_LIMIT_S), str(MEMORY_LIMIT), str(NICE)]
    wrapped = [sys.executable, "-m", "taos.webactions.child_limits", *limits, "--", *argv]
    return subprocess.Popen(  # noqa: S603 - argv dari konstanta + nama profil tervalidasi, tanpa shell
        wrapped, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=dict(env), start_new_session=True, close_fds=True, text=True, encoding="utf-8",
        errors="replace",
    )  # fmt: skip


def child_env() -> dict[str, str]:
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "HOME") if k in os.environ}
    return {**keep, "TAOS_HOME": str(taos_home()), "PYTHONUNBUFFERED": "1"}


def build_argv(profile: str, *, refresh_only: bool) -> list[str]:
    argv = [sys.executable, "-m", "taos", "data", "backfill", "--progress-json",
            "--profile", profile, "--budget-minutes", str(BUDGET_MINUTES)]  # fmt: skip
    return [*argv, "--refresh-only"] if refresh_only else argv


def parse_progress(line: str) -> dict[str, object] | None:
    """Satu baris kemajuan dari anak, atau None. Hanya kode pendek dan angka yang lolos."""
    try:
        decoded: object = json.loads(line)
    except (ValueError, RecursionError, MemoryError):  # JSON bersarang dalam = RecursionError
        return None
    if not isinstance(decoded, dict):
        return None
    raw = cast("dict[str, object]", decoded)
    rows, status = raw.get("rows"), activity.status_code(raw.get("status"))
    if (
        not set(raw) <= _KEYS
        or raw.get("kind") not in _KINDS
        or status is None
        or isinstance(rows, bool)
        or not isinstance(rows, int)
        or not 0 <= rows <= MAX_ROWS
    ):
        return None
    clean: dict[str, object] = {"kind": raw["kind"], "rows": rows, "status": status}
    for key in ("symbol", "timeframe", "month", "error"):
        value = raw.get(key)
        if value is not None and activity.code(value) is None:
            return None
        clean[key] = value
    return clean


def record_progress(parsed: Mapping[str, object]) -> None:
    attrs = {"symbol": parsed["symbol"], "timeframe": parsed["timeframe"], "slot": parsed["month"],
             "count": parsed["rows"], "error": parsed["error"]}  # fmt: skip
    present = {k: v for k, v in attrs.items() if v is not None}
    activity.point("data", f"hub_{parsed['kind']}", str(parsed["status"]), **present)


@dataclass
class HubJob:
    job: Job
    _stop: Callable[[], None]

    def stop(self) -> None:
        self._stop()


def hub_job(  # noqa: PLR0913 - injeksi test: spawn, env, tenggat
    paths: ProfilePaths,
    config: TaosConfig,
    *,
    spawn: Spawn = spawn_child,
    env: Callable[[], dict[str, str]] = child_env,
    wall_s: float = WALL_LIMIT_S,
    grace_s: float = KILL_GRACE_S,
) -> HubJob | None:
    if not config.datahub.enabled or not targets_for_config(config):
        return None
    schedule = Schedule.parse(CRON, timezone="UTC")
    running: list[Child] = []
    lock = threading.Lock()

    def signal_group(child: Child, sig: signal.Signals) -> None:
        with lock, contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            if child.poll() is None:  # belum di-reap: pid tidak mungkin dipakai ulang
                os.killpg(child.pid, sig)

    def terminate(child: Child) -> None:
        """SIGTERM ke grup proses; bila masih hidup setelah masa tenggang, SIGKILL."""
        if child.poll() is not None:
            return
        signal_group(child, signal.SIGTERM)
        hard = threading.Timer(grace_s, signal_group, args=(child, signal.SIGKILL))
        hard.daemon = True
        hard.start()

    def run(_slot: object) -> str:
        argv = build_argv(paths.name, refresh_only=not config.datahub.auto_backfill)
        child = spawn(argv, env())
        with lock:
            running.append(child)

        timed_out = threading.Event()  # tenggat wall-clock: pembunuhan oleh KITA = galat sungguhan

        def expire(victim: Child = child) -> None:
            timed_out.set()
            terminate(victim)

        timer = threading.Timer(wall_s, expire)
        timer.daemon = True
        timer.start()
        try:
            seen = _drain(child)
            code = child.wait()
        finally:
            timer.cancel()
            terminate(child)
            with lock:
                running.remove(child)
        if code == EXIT_BUSY:
            return "another writer holds the hub; skipped"
        if code == EXIT_COOLDOWN:
            return "cooling down after a rate limit or ban; skipped"
        if code == EXIT_SERIES_ERRORS:  # sudah tampil sebagai kejadian aktivitas; bukan traceback
            return f"finished with series errors (exit 1); {seen} progress event(s)"
        if code == -signal.SIGTERM and not timed_out.is_set():
            # `systemctl restart/stop` mengirim SIGTERM ke seluruh cgroup (anak ikut mati), atau
            # `stop()` kita saat shutdown: bukan galat, run berikutnya melanjutkan.
            return "interrupted by SIGTERM (daemon restart/shutdown); resumes on the next run"
        if code != EXIT_OK:
            raise RuntimeError(f"data hub sync exited with code {code}")
        return f"synced; {seen} progress event(s)"

    def stop() -> None:
        for child in list(running):
            terminate(child)

    return HubJob(Job(JOB_NAME, schedule, run), stop)


def _drain(child: Child) -> int:
    seen = 0
    stream = child.stdout
    if stream is None:
        return seen
    while line := stream.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE and not line.endswith("\n"):
            while (rest := stream.readline(MAX_LINE + 1)) and not rest.endswith("\n"):
                pass  # buang sisa baris yang kelewat panjang tanpa menampungnya
            continue
        parsed = parse_progress(line.strip())
        if parsed is not None:
            record_progress(parsed)
            seen += 1
    return seen
