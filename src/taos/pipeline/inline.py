"""`taos board run <nama> --inline`: kerjakan run baru di foreground, tanpa daemon.

Pengaman sama dengan pekerja daemon (B49): handler yang sama (`board_handlers`, tanpa toolset
trade/memori/delegasi), budget LLM harian yang sama (tugas LLM tidak diklaim saat habis), lease +
heartbeat + at-most-once yang sama (`BoardRunner`). Tambahannya:

- Bila daemon `taos run` sedang memegang profil, `--inline` ditolak SEBELUM apa pun diantrikan
  (antre biasa tanpa `--inline` tetap bisa).
- Paper: lock profil (`run.lock`) dipegang selama run; runtime paper dirakit tanpa menyalakan loop
  trading (guardian, sync, rekonsiliasi).
- Shadow/live_micro (B57, opt-in `pipeline.inline_live`): TIDAK ada runtime dan TIDAK ada lock
  profil — pekerja dari `taos.board_scope` (tanpa OMS/venue/kunci venue), jadi daemon dan stop
  guardian-nya tetap bisa (re)start kapan saja. Ini pengganti alasan lama "hanya paper": lock
  profil di proses foreground akan menghalangi guardian di profil yang menyentuh venue sungguhan.
- Hanya run yang baru diantrikan yang diklaim; run lain di papan menunggu daemon.
- Berhenti bila run selesai, tidak ada lagi yang bisa dikerjakan (budget habis, kill switch,
  handler tidak ada), atau batas waktu tercapai; sisa tugas tetap di papan untuk daemon.
"""

import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from taos.board_scope import LIVE_BOARD_MODES as LIVE_INLINE_MODES
from taos.board_scope import BoardMarket, BoardScope, scope_runner
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.live_runtime import live_public_source, live_venue_name
from taos.llm.types import ModelClient
from taos.llm_budget import budget_exhausted
from taos.marketdata.source import MarketDataSource
from taos.oms.periodic import utcnow
from taos.pipeline.dag import DagError
from taos.pipeline.handlers import Handlers
from taos.pipeline.jobs import enqueue_pipeline
from taos.pipeline.queries import get_run, run_tasks
from taos.pipeline.runner import BoardRunner, Budget
from taos.pipeline.template import TemplateError
from taos.pipeline.views import render_run
from taos.pipeline.wiring import board_handlers, breaker_policy
from taos.runtime import (
    ProfileBusyError,
    RuntimeConfigError,
    build_paper_runtime,
    profile_lock,
    running_pid,
)

Write = Callable[[str], None]
FOOTER = (
    "Ini usulan, bukan order: tidak ada yang dieksekusi. Order tetap hanya lewat Risk Engine → OMS."
)


@dataclass(frozen=True)
class InlineOptions:
    wait: timedelta = timedelta(minutes=30)
    poll_s: float = 1.0


def run_inline(  # noqa: PLR0913 - injeksi test (sumber data, model), keyword-only
    paths: ProfilePaths,
    config: TaosConfig,
    name: str,
    write: Write,
    *,
    source: MarketDataSource | None = None,
    model: ModelClient | None = None,
    options: InlineOptions | None = None,
) -> int:
    refusal = _refusal(config, paths, name)
    if refusal is not None:
        write(refusal)
        return 1
    options = options or InlineOptions()
    if config.mode != "paper":
        return run_live_inline(paths, config, name, write, source=source, model=model,
                               options=options)  # fmt: skip
    try:
        with profile_lock(paths):
            return _locked(
                paths, config, name, write,
                source=source, model=model, options=options,
            )  # fmt: skip
    except ProfileBusyError:
        write(daemon_busy(paths, name))
        return 1


def daemon_busy(paths: ProfilePaths, name: str) -> str:
    return (f"Error: the daemon (taos run) holds profile '{paths.name}'; --inline refused and"
            " nothing was queued. Queue it for the daemon instead:"
            f" taos board run {name} --profile {paths.name}")  # fmt: skip


def _refusal(config: TaosConfig, paths: ProfilePaths, name: str) -> str | None:
    if not config.pipeline.enabled:
        return "Error: the pipeline board is off (pipeline.enabled: false)"
    queue = f"queue it for the daemon: taos board run {name} --profile {paths.name}"
    if config.mode not in {"paper", *LIVE_INLINE_MODES}:
        return f"Error: --inline does not run in mode {config.mode}; {queue}"
    if config.mode != "paper" and not config.pipeline.inline_live:
        return (f"Error: --inline on a {config.mode} profile needs pipeline.inline_live: true"
                f" (B57); or {queue}")  # fmt: skip
    return None


def _locked(  # noqa: PLR0913 - lanjutan run_inline di bawah lock profil
    paths: ProfilePaths,
    config: TaosConfig,
    name: str,
    write: Write,
    *,
    source: MarketDataSource | None,
    model: ModelClient | None,
    options: InlineOptions,
) -> int:
    try:
        # Loop trading tidak dinyalakan (tanpa start): hanya market data on-demand + journal.
        runtime = build_paper_runtime(
            paths.name, source=source, config=config, reconcile_on_start=False
        )
    except RuntimeConfigError as exc:
        write(f"Error: {exc}")
        return 1
    try:
        run_id = _enqueue(paths, name, write)
        if run_id is None:
            return 1
        handlers = Handlers.of(*board_handlers(paths, config, runtime, model))
        budget: Budget = lambda: budget_exhausted(runtime.oms, config)  # noqa: E731
        runner = BoardRunner(
            paths.state_db, handlers, lease=timedelta(seconds=config.pipeline.lease_s),
            workers=config.pipeline.workers, budget=budget,
            max_run_age=timedelta(hours=config.pipeline.max_run_age_h),
            policy=breaker_policy(config), only_run=run_id,
        )  # fmt: skip
        try:
            return drive(runner, paths.state_db, run_id, write, handlers=handlers, budget=budget,
                         options=options)  # fmt: skip
        finally:
            runner.close()
    finally:
        runtime.close()


def run_live_inline(  # noqa: PLR0913 - lanjutan run_inline untuk shadow/live_micro
    paths: ProfilePaths,
    config: TaosConfig,
    name: str,
    write: Write,
    *,
    source: MarketDataSource | None,
    model: ModelClient | None,
    options: InlineOptions,
) -> int:
    """Shadow/live (B57): TANPA runtime dan TANPA lock profil.

    Lock profil tidak dipegang karena di profil yang menyentuh venue sungguhan daemon (dan stop
    guardian-nya) harus selalu bisa (re)start; papan itu sendiri tidak butuh lock karena tidak
    merakit OMS, venue, atau kunci. Daemon yang start di tengah jalan ikut mengerjakan papan
    secara aman lewat lease yang sama."""
    if running_pid(paths) is not None:
        write(daemon_busy(paths, name))
        return 1
    try:
        venue = live_venue_name(config)
        market = BoardMarket(source or live_public_source(config))
        scope = BoardScope.open(paths, venue=venue, market=market,
                                symbols=tuple(config.risk.allowlist.get(venue, ())))  # fmt: skip
    except RuntimeConfigError as exc:
        write(f"Error: {exc}")
        return 1
    try:
        run_id = _enqueue(paths, name, write)
        if run_id is None:
            return 1
        runner = scope_runner(paths, config, scope, model, only_run=run_id)
        try:
            return drive(runner, paths.state_db, run_id, write, handlers=runner.handlers,
                         budget=runner.budget, options=options)  # fmt: skip
        finally:
            runner.close()
    finally:
        scope.close()


def _enqueue(paths: ProfilePaths, name: str, write: Write) -> str | None:
    trigger = f"cli-inline:{datetime.now(UTC).isoformat(timespec='microseconds')}"
    try:
        run_id = enqueue_pipeline(paths, name, trigger)
    except (TemplateError, DagError) as exc:
        write(f"Error: {exc}")
        return None
    if run_id is None:
        write("Error: a run with this trigger already exists; try again")
        return None
    write(f"Running pipeline {name} as {run_id} in the foreground (no daemon).")
    return run_id


def drive(  # noqa: PLR0913 - loop foreground, injeksi jam/tidur untuk test
    runner: BoardRunner,
    state_db: Path,
    run_id: str,
    write: Write,
    *,
    handlers: Handlers,
    budget: Budget,
    options: InlineOptions,
    clock: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Putar runner sampai run selesai, macet, atau batas waktu; 0 bila run `done`."""
    deadline = clock() + options.wait
    seen: dict[str, tuple[str, int]] = {}
    with closing(db.open_database(state_db, "state")) as conn:
        while True:
            runner.step()
            seen = _report(conn, run_id, seen, write)
            # Urutan penting: cek macet DULU, baru status run. Pekerja melepas slot setelah hasilnya
            # tercatat, jadi status yang dibaca sesudahnya sudah memuat tugas terakhir (tanpa ini,
            # tugas penutup yang selesai di antara dua bacaan terlihat sebagai "macet").
            stalled = _stalled(conn, run_id, runner, handlers, budget)
            status = _run_status(conn, run_id)
            stop = stalled if status == "running" else f"Run {run_id} finished: {status}."
            if stop is None and clock() >= deadline:
                stop = f"Gave up waiting after {options.wait}; open tasks stay on the board."
            if stop is not None:
                return _finish(conn, run_id, stop, status, write)
            sleep(options.poll_s)


def _report(
    conn: sqlite3.Connection, run_id: str, seen: dict[str, tuple[str, int]], write: Write
) -> dict[str, tuple[str, int]]:
    """Cetak setiap perubahan status/percobaan tugas; kembalikan keadaan terbaru (salinan baru)."""
    current = {t.key: (t.status, t.attempts) for t in run_tasks(conn, run_id)}
    for task in run_tasks(conn, run_id):
        if seen.get(task.key) != current[task.key]:
            error = f" — {task.error}" if task.error and task.status != "done" else ""
            write(f"  {task.key} [{task.kind}] {task.status}"
                  f" (attempt {task.attempts}/{task.max_attempts}){error}")  # fmt: skip
    return current


def _run_status(conn: sqlite3.Connection, run_id: str) -> str:
    run = get_run(conn, run_id)
    return run.status if run is not None else "missing"


def _stalled(
    conn: sqlite3.Connection,
    run_id: str,
    runner: BoardRunner,
    handlers: Handlers,
    budget: Budget,
) -> str | None:
    """Alasan berhenti bila tidak ada pekerja aktif dan tidak ada tugas `ready` yang bisa diklaim.

    Tugas `ready` yang menunggu backoff atau pemutus tetap ditunggu (sampai batas waktu); tugas
    tanpa handler (tanpa kunci LLM) atau tugas LLM saat budget habis tidak akan pernah diklaim."""
    if runner.free_slots < runner.workers:
        return None
    paused = runner.pause_reason()
    if paused is not None:
        return f"Nothing more can run inline: {paused}."
    reason = budget()
    usable = handlers.kinds - handlers.llm_kinds() if reason else handlers.kinds
    ready = {t.kind for t in run_tasks(conn, run_id) if t.status in {"ready", "claimed"}}
    if ready & usable:
        return None
    waiting = ", ".join(sorted(ready)) or "none"
    why = reason or "no handler for these task kinds in this process (LLM key missing?)"
    return f"Nothing more can run inline: {why}. Waiting kinds: {waiting}."


def _finish(conn: sqlite3.Connection, run_id: str, stop: str, status: str, write: Write) -> int:
    write(stop)
    for line in render_run(conn, run_id) or []:
        write(line)
    write(FOOTER)
    if status != "done":
        write("Unfinished tasks stay on the board; the daemon (taos run) continues them, or"
              f" cancel with: taos board cancel {run_id}")  # fmt: skip
    return 0 if status == "done" else 1
