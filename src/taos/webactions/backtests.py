"""Job backtest di latar dari web (U3): CLI `taos backtest run|walkforward --json` sebagai anak.

- Kode yang sama dengan CLI (proses anak `python -m taos backtest ...`), jadi aturannya identik.
  Anak tidak pernah menulis journal/OMS; paling jauh ia mengisi cache candle tertutup (selagi daemon
  memegang `market.duckdb`, cache di memori saja). `sweep` (in-sample) tidak ditawarkan.
- Review M4: rentang <= 365 hari dan <= 3 tahun ke belakang (skema), jumlah candle dibatasi per
  timeframe strategi, dan halaman API publik di anak diberi tempo (`TAOS_BACKTEST_PAGES_PER_S`)
  serta batas halaman (`TAOS_BACKTEST_MAX_PAGES`) agar IP Pi tidak kena batas laju bursa.
- Paling banyak SATU job per profil; `nice 10`, batas CPU 900 s, wall-clock 1200 s, ruang alamat
  1,5 GiB, keluaran 256 KiB. Bisa dibatalkan (SIGTERM ke grup proses, SIGKILL setelah 5 s).
- Hasil (JSON CLI) disimpan di `backtest_jobs` (state.db) agar UI bisa menampilkannya.
  Job yang tertinggal `queued/running` saat daemon start = `interrupted`.
"""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol, cast

from taos.backtest.data import MAX_PAGES_ENV, PACE_ENV
from taos.backtest.market import ATR_TIMEFRAME
from taos.config.profile import ProfilePaths, taos_home
from taos.journal import db
from taos.journal.db import transaction
from taos.marketdata.source import timeframe_delta
from taos.obs.redaction import redact_log
from taos.skills.loader import Strategy, load_strategies
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome, new_id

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
    return argv


def limited_argv(argv: Sequence[str]) -> list[str]:
    """Review M5: tanpa `preexec_fn` (kode Python antara fork dan exec di daemon multithread).
    Batas dipasang oleh interpreter baru (`child_limits`), yang lalu exec perintah aslinya."""
    limits = [str(CPU_LIMIT_S), str(MEMORY_LIMIT), str(NICE)]
    return [sys.executable, "-m", "taos.webactions.child_limits", *limits, "--", *argv]


def spawn_child(argv: Sequence[str], env: dict[str, str]) -> Child:
    # start_new_session = setsid() di C setelah fork: grup proses sendiri untuk killpg.
    return subprocess.Popen(  # noqa: S603 - argv dari parameter tervalidasi, tanpa shell
        limited_argv(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=env, start_new_session=True, close_fds=True,
    )  # fmt: skip


PAGES_PER_S = 2
MAX_PAGES = 300
MAX_CANDLES = 60_000


def child_env() -> dict[str, str]:
    """Lingkungan minimal: tanpa variabel rahasia daemon; halaman API publik diberi tempo."""
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "HOME") if k in os.environ}
    return {
        **keep, "TAOS_HOME": str(taos_home()), "PYTHONUNBUFFERED": "1",
        PACE_ENV: str(PAGES_PER_S), MAX_PAGES_ENV: str(MAX_PAGES),
    }  # fmt: skip


def candle_count(strategy: Strategy, params: dict[str, object]) -> int:
    """Perkiraan candle yang diambil (seri strategi + seri ATR 1 jam, per simbol)."""
    span = date.fromisoformat(str(params["to"])) - date.fromisoformat(str(params["from"]))
    period = timedelta(days=span.days)
    series = {strategy.spec.timeframe, ATR_TIMEFRAME}
    per_symbol = sum(period // timeframe_delta(tf) for tf in series)
    return per_symbol * len(strategy.spec.symbols)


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
    ) -> None:
        self._paths = paths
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
        found = [s for s in load_strategies(self._paths.skills).strategies if s.spec.name == name]
        if not found:
            raise Refused("unknown_strategy", f"strategy {name} does not load")
        if candle_count(found[0], params) > MAX_CANDLES:
            raise Refused("span_too_large", f"more than {MAX_CANDLES} candles; shorten the period")
        with self._lock:
            if self._running is not None:
                raise Refused("job_running", "a backtest job is already running")
            job_id = new_id("bt")
            self._insert(job_id, params, ctx)
            self._running = _Running(job_id)
            argv = build_argv(ctx.profile, params)
            self._thread = threading.Thread(target=self._run, args=(job_id, argv),
                                            name="taos-backtest-job", daemon=True)  # fmt: skip
            self._thread.start()
        return Outcome("accepted", "queued", {"job_id": job_id})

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

    def _run(self, job_id: str, argv: list[str]) -> None:
        try:
            self._update(job_id, status="running", started_at=self._clock().isoformat())
            status, fields = self._execute(job_id, argv)
        except Exception as exc:
            _log.exception("backtest job %s failed", job_id)
            status, fields = "failed", {"error": type(exc).__name__}
        finally:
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
