"""Job backtest di latar dari web (U3): CLI `taos backtest run|walkforward --json` sebagai anak.

- Kode yang sama dengan CLI (proses anak `python -m taos backtest ...`), jadi aturannya identik;
  daemon memegang cache candle, sehingga anak memakai cache di memori: tidak ada tulisan ke data
  live. `sweep` (in-sample) tidak ditawarkan.
- Paling banyak SATU job per profil; `nice 10`, batas CPU 900 s, wall-clock 1200 s, ruang alamat
  1,5 GiB, keluaran 256 KiB. Bisa dibatalkan (SIGTERM ke grup proses, SIGKILL setelah 5 s).
- Hasil (JSON CLI) disimpan di `backtest_jobs` (state.db) agar UI bisa menampilkannya.
  Job yang tertinggal `queued/running` saat daemon start = `interrupted`.
"""

import contextlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast

from taos.config.profile import ProfilePaths, taos_home
from taos.journal import db
from taos.journal.db import transaction
from taos.obs.redaction import redact_log
from taos.skills.loader import load_strategies
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome, new_id
from taos.webactions.strategy_versions import VersionStore

_log = logging.getLogger("taos.webactions")
CPU_LIMIT_S = 900
WALL_LIMIT_S = 1200
MEMORY_LIMIT = 1536 * 1024 * 1024
MAX_OUTPUT = 256 * 1024
KILL_GRACE_S = 5.0
NICE = 10
SUMMARY_KEYS = ("net_return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct")


class Child(Protocol):
    pid: int
    returncode: int | None

    def communicate(
        self,
        input: bytes | None = None,
        timeout: float | None = None,
    ) -> tuple[bytes, bytes]: ...

    def wait(self, timeout: float | None = None) -> int: ...


type Spawn = Callable[[Sequence[str], dict[str, str]], Child]


def build_argv(profile: str, params: dict[str, object]) -> list[str]:
    """Argumen CLI dari parameter yang SUDAH divalidasi skema (tanpa shell)."""
    mode = str(params["mode"])
    argv = [sys.executable, "-m", "taos", "backtest", mode, str(params["strategy"]),
            "--profile", profile, "--from", str(params["from"]), "--to", str(params["to"]),
            "--json"]  # fmt: skip
    for key, flag in (("fee_bps", "--fee-bps"), ("slippage_bps", "--slippage-bps")):
        if params.get(key) is not None:
            argv += [flag, str(params[key])]
    if mode == "walkforward":
        for key in ("train", "test", "step", "holdout"):
            if params.get(key) is not None:
                argv += [f"--{key}", str(params[key])]
        for entry in cast("list[str]", params.get("grid") or []):
            argv += ["--grid", entry]
    if params.get("skills_dir") is not None:
        argv += ["--skills-dir", str(params["skills_dir"])]
    return argv


def _limits() -> None:  # pragma: no cover - berjalan di proses anak sebelum exec
    import resource  # noqa: PLC0415

    os.nice(NICE)
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_S, CPU_LIMIT_S + 10))
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))


def spawn_child(argv: Sequence[str], env: dict[str, str]) -> Child:
    return subprocess.Popen(  # noqa: S603 - argv dari parameter tervalidasi, tanpa shell
        list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env, start_new_session=True, preexec_fn=_limits,  # noqa: PLW1509
    )  # fmt: skip


def child_env() -> dict[str, str]:
    """Lingkungan minimal: tanpa variabel rahasia daemon."""
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "HOME") if k in os.environ}
    return {**keep, "TAOS_HOME": str(taos_home()), "PYTHONUNBUFFERED": "1"}


@dataclass
class _Running:
    job_id: str
    child: Child | None = None
    cancelled: bool = False


def _utcnow() -> datetime:
    return datetime.now(UTC)


class BacktestJobs:
    def __init__(
        self,
        paths: ProfilePaths,
        *,
        spawn: Spawn = spawn_child,
        wall_s: float = WALL_LIMIT_S,
        clock: Callable[[], datetime] = _utcnow,
        versions: VersionStore | None = None,
    ) -> None:
        self._paths = paths
        self._versions = versions
        self._spawn = spawn
        self._wall_s = wall_s
        self._clock = clock
        self._lock = threading.Lock()
        self._running: _Running | None = None
        self._thread: threading.Thread | None = None

    def executors(self) -> dict[str, Executor]:
        return {"backtest": self.start, "backtest-cancel": self.cancel}

    def recover(self) -> None:
        with closing(db.open_database(self._paths.state_db, "state")) as conn, transaction(conn):
            conn.execute(
                "UPDATE backtest_jobs SET status = 'interrupted', finished_at = ?"
                " WHERE status IN ('queued', 'running')",
                (self._clock().isoformat(),),
            )

    def start(self, params: dict[str, object], ctx: Context) -> Outcome:
        name = str(params["strategy"])
        version = self._version(name, params.get("version_id"))
        if version is None and all(
            s.spec.name != name for s in load_strategies(self._paths.skills).strategies
        ):
            raise Refused("unknown_strategy", f"strategy {name} does not load")
        with self._lock:
            if self._running is not None:
                raise Refused("job_running", "a backtest job is already running")
            job_id = new_id("bt")
            stored = params if version is None else {**params, "sha256": version[1]}
            self._insert(job_id, stored, ctx)
            self._running = _Running(job_id)
            staging = _stage(name, version[0]) if version is not None else None
            argv = build_argv(ctx.profile, {**params, "skills_dir": staging})
            self._thread = threading.Thread(target=self._run, args=(job_id, argv, staging),
                                            name="taos-backtest-job", daemon=True)  # fmt: skip
            self._thread.start()
        return Outcome("accepted", "queued", {"job_id": job_id})

    def _version(self, name: str, version_id: object) -> tuple[str, str] | None:
        """U4b: (isi, sha256) versi tersimpan yang diminta; None = berkas strategi saat ini."""
        if version_id is None:
            return None
        found = None if self._versions is None else self._versions.get(name, int(str(version_id)))
        if found is None:
            raise Refused("unknown_version", f"version {version_id} of {name} does not exist")
        return found.content, found.sha256

    def cancel(self, params: dict[str, object], _ctx: Context) -> Outcome:
        job_id = str(params["job_id"])
        with self._lock:
            running = self._running
            if running is None or running.job_id != job_id:
                return Outcome("done", "not_running", {"job_id": job_id})
            running.cancelled = True
            child = running.child
        if child is not None:
            _terminate(child)
        return Outcome("done", "cancelled", {"job_id": job_id})

    def close(self) -> None:
        with self._lock:
            running = self._running
            if running is not None:
                running.cancelled = True
        if running is not None and running.child is not None:
            _terminate(running.child)
        if self._thread is not None:
            self._thread.join(KILL_GRACE_S + 2)

    # --- jalannya job ----------------------------------------------------------------------

    def _run(self, job_id: str, argv: list[str], staging: str | None = None) -> None:
        try:
            self._update(job_id, status="running", started_at=self._clock().isoformat())
            status, fields = self._execute(job_id, argv)
        except Exception as exc:
            _log.exception("backtest job %s failed", job_id)
            status, fields = "failed", {"error": type(exc).__name__}
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            with self._lock:
                running, self._running = self._running, None
        if running is not None and running.cancelled and status not in {"done"}:
            status = "cancelled"
        self._update(job_id, status=status, finished_at=self._clock().isoformat(), **fields)

    def _execute(self, job_id: str, argv: list[str]) -> tuple[str, dict[str, object]]:
        child = self._spawn(argv, child_env())
        with self._lock:
            if self._running is not None and self._running.job_id == job_id:
                self._running.child = child
                if self._running.cancelled:
                    _terminate(child)
        try:
            out, err = child.communicate(timeout=self._wall_s)
        except subprocess.TimeoutExpired:
            _terminate(child)
            return "timeout", {"error": f"stopped after the {int(self._wall_s)} s limit"}
        return _parse(child.returncode, out, err)

    def _insert(self, job_id: str, params: dict[str, object], ctx: Context) -> None:
        with closing(db.open_database(self._paths.state_db, "state")) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO backtest_jobs (id, strategy, mode, params, status, requested_by,"
                " node, action_id, created_at) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
                (job_id, params["strategy"], params["mode"], json.dumps(_stored(params)),
                 ctx.identity.login, ctx.identity.node, ctx.action_id,
                 self._clock().isoformat()),
            )  # fmt: skip

    def _update(self, job_id: str, **fields: object) -> None:
        columns = ", ".join(f"{k} = ?" for k in fields)
        with closing(db.open_database(self._paths.state_db, "state")) as conn, transaction(conn):
            conn.execute(f"UPDATE backtest_jobs SET {columns} WHERE id = ?",  # noqa: S608
                         (*fields.values(), job_id))  # fmt: skip


def _stage(name: str, content: str) -> str:
    """Folder skills sementara privat (0700) berisi satu versi; dihapus setelah job selesai.
    Berkas strategi profil tidak disentuh."""
    root = tempfile.mkdtemp(prefix="taos-bt-")
    folder = os.path.join(root, name)
    os.mkdir(folder, 0o700)
    fd = os.open(os.path.join(folder, "SKILL.md"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    return root


def _stored(params: dict[str, object]) -> dict[str, object]:
    return {
        k: v for k, v in params.items() if k not in {"strategy", "mode"} and v not in (None, [])
    }


def _parse(code: int | None, out: bytes, err: bytes) -> tuple[str, dict[str, object]]:
    text = out[: MAX_OUTPUT + 1].decode("utf-8", errors="replace")
    if code == 0 and len(out) <= MAX_OUTPUT:
        try:
            result = json.loads(text)
        except ValueError:
            result = None
        if isinstance(result, dict):
            data = cast("dict[str, Any]", result)
            return "done", {"exit_code": 0, "result": json.dumps(data),
                            "summary": json.dumps(summary(data))}  # fmt: skip
    tail = (text.strip() or err.decode("utf-8", errors="replace").strip())[-2000:]
    reason = "output too large" if len(out) > MAX_OUTPUT else (tail or f"exit code {code}")
    return "failed", {"exit_code": code, "error": redact_log(reason)}


def summary(result: dict[str, Any]) -> dict[str, str]:
    key = "out_of_sample" if result.get("kind") == "walkforward" else "metrics"
    metrics: object = result.get(key)
    if not isinstance(metrics, dict):
        return {}
    found = cast("dict[str, object]", metrics)
    return {k: str(found[k]) for k in SUMMARY_KEYS if found.get(k) is not None}


def _terminate(child: Child) -> None:
    """SIGTERM ke grup proses anak, SIGKILL bila masih hidup setelah tenggat."""
    if child.pid <= 1:  # pid 0/1 = grup proses sendiri / init: jangan pernah dikirimi sinyal
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(child.pid, signal.SIGTERM)

    def later() -> None:
        try:
            child.wait(KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(child.pid, signal.SIGKILL)

    threading.Thread(target=later, daemon=True).start()
