"""Job backtest di latar dari web (U3): CLI `taos backtest run|walkforward --json` sebagai anak.

- Kode yang sama dengan CLI (proses anak `python -m taos backtest ...`), jadi aturannya identik.
  Anak tidak pernah menulis journal/OMS; paling jauh ia mengisi cache candle tertutup (selagi daemon
  memegang `market.duckdb`, cache di memori saja). `sweep` (in-sample) tidak ditawarkan.
- Review M4: rentang <= 365 hari dan <= 3 tahun ke belakang (skema), jumlah candle dibatasi per
  timeframe strategi, dan halaman API publik di anak diberi tempo (`TAOS_BACKTEST_PAGES_PER_S`)
  serta batas halaman (`TAOS_BACKTEST_MAX_PAGES`) agar IP Pi tidak kena batas laju bursa.
- Paling banyak SATU job per profil; `nice 10`, batas CPU 900 s, wall-clock 1200 s, heap
  (`RLIMIT_DATA`, dipasang `child_limits`) 1,5 GiB, keluaran 256 KiB. Bisa dibatalkan (SIGTERM
  ke grup proses, SIGKILL setelah 5 s).
- Hasil (JSON CLI) disimpan di `backtest_jobs` (state.db) agar UI bisa menampilkannya.
  Job yang tertinggal `queued/running` saat daemon start = `interrupted`.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from taos.backtest.data import MAX_PAGES_ENV, PACE_ENV
from taos.backtest.market import ATR_TIMEFRAME
from taos.config.profile import ProfilePaths, taos_home
from taos.journal import db
from taos.journal.db import transaction
from taos.marketdata.source import timeframe_delta
from taos.obs import activity
from taos.obs.redaction import redact_log
from taos.skills.loader import Strategy, load_strategies
from taos.webactions.backtest_trials import record_web_trial
from taos.webactions.child_proc import JOIN_S, Child, Limits, supervise
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome, new_id
from taos.webactions.strategy_versions import VersionStore

_log = logging.getLogger("taos.webactions")
CPU_LIMIT_S = 900
WALL_LIMIT_S = 1200
MEMORY_LIMIT = 1536 * 1024 * 1024
MAX_OUTPUT = 256 * 1024
MAX_STDERR = 64 * 1024
KILL_GRACE_S = 5.0
NICE = 10
SUMMARY_KEYS = ("net_return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct")


type Spawn = Callable[[Sequence[str], dict[str, str]], Child]


def build_argv(profile: str, params: dict[str, object]) -> list[str]:
    """Argumen CLI dari parameter yang SUDAH divalidasi skema (tanpa shell)."""
    mode = str(params["mode"])
    argv = [sys.executable, "-m", "taos", "backtest", mode, str(params["strategy"]),
            "--profile", profile, "--from", str(params["from"]), "--to", str(params["to"]),
            "--json", "--no-record"]  # fmt: skip
    # Q1 (B64): anak tidak menulis state.db; daemon mencatat percobaan dari JSON-nya.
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


def limited_argv(argv: Sequence[str]) -> list[str]:
    """Review M5: tanpa `preexec_fn` (kode Python antara fork dan exec di daemon multithread).
    Batas dipasang oleh interpreter baru (`child_limits`, heap = RLIMIT_DATA), lalu exec."""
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
    strategy: str = ""
    mode: str = ""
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
        # U4b: versi tersimpan dijalankan dari folder sementara; batas candle (review M4)
        # dihitung dari spesifikasi versi itu sendiri, bukan berkas profil saat ini.
        staging = _stage(name, version[0]) if version is not None else None
        try:
            skills = Path(staging) if staging is not None else self._paths.skills
            found = [s for s in load_strategies(skills).strategies if s.spec.name == name]
            if not found:
                raise Refused("unknown_strategy", f"strategy {name} does not load")
            if candle_count(found[0], params) > MAX_CANDLES:
                raise Refused("span_too_large",
                              f"more than {MAX_CANDLES} candles; shorten the period")  # fmt: skip
            return self._launch(params, ctx, version, staging)
        except BaseException:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            raise

    def _launch(
        self,
        params: dict[str, object],
        ctx: Context,
        version: tuple[str, str] | None,
        staging: str | None,
    ) -> Outcome:
        with self._lock:
            if self._running is not None:
                raise Refused("job_running", "a backtest job is already running")
            job_id = new_id("bt")
            stored = params if version is None else {**params, "sha256": version[1]}
            self._insert(job_id, stored, ctx)
            self._running = _Running(job_id, str(params["strategy"]), str(params["mode"]))
            argv = build_argv(ctx.profile, {**params, "skills_dir": staging})
            # Monitor Live: span dibuka di sini (strategi/mode sudah diketahui), bukan di thread
            # job, agar thread job tidak menunggu lock hanya untuk telemetri.
            span = activity.start("backtest", str(params["strategy"]), job=job_id,
                                  mode=str(params["mode"]), limit_s=int(self._wall_s))  # fmt: skip
            self._thread = threading.Thread(target=self._run, args=(job_id, argv, staging, span),
                                            name="taos-backtest-job", daemon=True)  # fmt: skip
            try:
                self._thread.start()
            except BaseException:
                activity.end(span, "failed")  # review L: tidak ada span "berjalan" yang basi
                raise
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
        """Hanya menandai: sinyal dikirim pengawas (di bawah lock, anak belum di-reap)."""
        job_id = str(params["job_id"])
        with self._lock:
            running = self._running
            if running is None or running.job_id != job_id:
                return Outcome("done", "not_running", {"job_id": job_id})
            running.cancelled = True
        return Outcome("done", "cancelled", {"job_id": job_id})

    def close(self) -> None:
        with self._lock:
            if self._running is not None:
                self._running.cancelled = True
        if self._thread is not None:
            self._thread.join(KILL_GRACE_S + JOIN_S + 2)

    # --- jalannya job ----------------------------------------------------------------------

    def _run(self, job_id: str, argv: list[str], staging: str | None = None, span: int = 0) -> None:
        done: list[str] = []
        try:
            self._run_job(job_id, argv, staging, done)
        finally:
            # Review L: span selalu ditutup, juga bila pencatatan akhir job melempar.
            activity.end(span, done[0] if done else "failed")

    def _run_job(self, job_id: str, argv: list[str], staging: str | None, done: list[str]) -> None:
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
        if status == "done" and running is not None:
            fields = self._with_trial(running, fields)
        self._update(job_id, status=status, finished_at=self._clock().isoformat(), **fields)
        done.append(status)  # kode status saja; keluaran/stderr anak tidak pernah

    def _with_trial(self, running: _Running, fields: Mapping[str, object]) -> dict[str, object]:
        """Mencatat percobaan; hasilnya (`trial_recorded`) masuk ringkasan job (review L2)."""
        try:
            recorded = self._record_trial(running, fields.get("result"))
        except Exception:  # review M1: batas terakhir; job yang sukses tetap `done`
            _log.warning("backtest job %s: trial not recorded", running.job_id, exc_info=True)
            recorded = False
        try:
            found: object = json.loads(str(fields.get("summary")))
        except ValueError:
            found = None
        base = cast("dict[str, object]", found) if isinstance(found, dict) else {}
        return {**fields, "summary": json.dumps({**base, "trial_recorded": recorded})}

    def _record_trial(self, running: _Running, result: object) -> bool:
        try:
            parsed: object = json.loads(str(result))
        except ValueError:
            parsed = None
        return record_web_trial(self._paths.state_db, running.job_id, parsed,
                                strategy=running.strategy, mode=running.mode,
                                now=self._clock())  # fmt: skip

    def _execute(self, job_id: str, argv: list[str]) -> tuple[str, dict[str, object]]:
        child = self._spawn(argv, child_env())
        with self._lock:
            running = self._running if self._running and self._running.job_id == job_id else None
            if running is not None:
                running.child = child
        limits = Limits(self._wall_s, MAX_OUTPUT + 1, MAX_STDERR, KILL_GRACE_S)
        done = supervise(child, self._lock, lambda: running is not None and running.cancelled,
                         limits)  # fmt: skip
        if done.timed_out:
            return "timeout", {"error": f"stopped after the {int(self._wall_s)} s limit"}
        return _parse(done.code, done.out, done.err)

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
    out = {k: str(found[k]) for k in SUMMARY_KEYS if found.get(k) is not None}
    return {
        **out,
        **_rejection_summary(result),
        **_edge_summary(result.get("significance")),
        **_overfit_summary(result.get("overfit")),
    }


def _rejection_summary(result: dict[str, Any]) -> dict[str, str]:
    """Sinyal vs ditolak Risk Engine (run tunggal): 0 trade karena SEMUA sinyal ditolak berbeda
    dengan strategi yang tidak memicu (Pi 13 Nov)."""
    signals, rejections = result.get("signals"), result.get("rejections")
    if (
        isinstance(signals, bool)
        or not isinstance(signals, int)
        or not isinstance(rejections, list)
    ):
        return {}
    return {"signals": str(signals), "rejected": str(len(cast("list[object]", rejections)))}


def _overfit_summary(block: object) -> dict[str, str]:
    """DSR + Monte Carlo (anti-overfitting) untuk daftar job dan bukti autopilot."""
    if not isinstance(block, dict):
        return {}
    data = cast("dict[str, object]", block)
    dsr, mc = data.get("dsr"), data.get("monte_carlo")
    pairs = (("overfit_trades", data.get("trades")),
             ("dsr_probability", _field(dsr, "probability")),
             ("mc_p95_drawdown_pct", _field(mc, "drawdown_p95_pct")),
             ("mc_prob_loss_pct", _field(mc, "prob_loss_pct")))  # fmt: skip
    return {k: str(v) for k, v in pairs if v is not None}


def _field(block: object, key: str) -> object:
    return cast("dict[str, object]", block).get(key) if isinstance(block, dict) else None


def _edge_summary(block: object) -> dict[str, str]:
    """Q1: status edge vs acak dan p terkoreksi untuk daftar job."""
    if not isinstance(block, dict):
        return {}
    sig = cast("dict[str, object]", block)
    pairs = (("significance_status", sig.get("status")), ("p_adjusted", sig.get("p_adjusted")))
    return {k: str(v) for k, v in pairs if v is not None}
