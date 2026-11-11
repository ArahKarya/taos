"""Pekerja papan di daemon (`taos run`): klaim tugas `ready`, jalankan lewat handler terdaftar.

- Satu thread Periodic mengklaim; tiap tugas dikerjakan di thread sendiri dengan koneksi
  state.db sendiri (paling banyak `workers` sekaligus).
- Budget LLM habis → jenis tugas ber-LLM tidak diklaim sama sekali (tugas menunggu `ready`,
  tanpa spam kegagalan). Handler yang menemukan budget habis di tengah jalan menunda tugasnya.
- Heartbeat: tiap putaran, lease tugas yang sedang dikerjakan diperpanjang (token sama, paling
  jauh sampai umur maksimum run) sebelum lease kedaluwarsa disapu. Panggilan LLM/child yang lambat
  tidak diklaim ulang dan dijalankan dua kali (biaya ganda). Pekerja yang lease-nya hilang tidak
  bisa memperpanjang maupun menyelesaikan (`Board.extend`/`Board.complete` memeriksa token).
"""

import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from taos.oms.periodic import Periodic, utcnow
from taos.pipeline.board import Board, CompleteHook
from taos.pipeline.breaker import BreakerPolicy
from taos.pipeline.handlers import Handler, Handlers, TaskDeferred, TaskFailed
from taos.pipeline.model import Claim

_log = logging.getLogger("taos.pipeline")
STOP_TIMEOUT_S = 10  # satu tenggat bersama untuk semua pekerja (B57)
DEFAULT_MAX_RUN_AGE = timedelta(hours=24)
SPAWN_RETRY = timedelta(seconds=30)
BEATS_PER_LEASE = 3  # perpanjang tiap sepertiga lease: dua putaran boleh terlewat

Budget = Callable[[], str | None]
Spawn = Callable[[Callable[[], None], str], object]


def _thread(target: Callable[[], None], name: str) -> threading.Thread:
    thread = threading.Thread(target=target, name=name, daemon=True)
    thread.start()
    return thread


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class BoardRunner(Periodic):
    def __init__(  # noqa: PLR0913 - titik perakitan, keyword-only
        self,
        state_db: Path,
        handlers: Handlers,
        *,
        lease: timedelta,
        workers: int = 2,
        interval_s: int = 5,
        budget: Budget | None = None,
        hook: CompleteHook | None = None,
        max_run_age: timedelta = DEFAULT_MAX_RUN_AGE,
        policy: BreakerPolicy | None = None,
        clock: Callable[[], datetime] = utcnow,
        spawn: Spawn | None = None,
        only_run: str | None = None,
        pause: Budget | None = None,
    ) -> None:
        super().__init__("taos-board", interval_s=interval_s, clock=clock)
        self._state_db = state_db
        self._handlers = handlers
        self._lease = lease
        self._workers = max(1, workers)
        self._budget = budget
        self._hook = hook
        self._max_run_age = max_run_age
        self._policy = policy
        self._spawn: Spawn = spawn or _thread
        self._only_run = only_run  # --inline: hanya run ini yang diklaim
        # Alasan berhenti mengklaim APA PUN (kill switch di shadow/live, B57); tugas yang sedang
        # berjalan tetap selesai karena hasilnya hanya usulan.
        self._pause = pause
        self._paused_reason: str | None = None
        self._board = Board.open(state_db, clock=clock, policy=policy)
        self._lock = threading.Lock()
        self._active = 0
        self._threads: list[object] = []
        self._waiting_reason: str | None = None
        self._id = worker_id()
        # task_id -> (klaim, heartbeat terakhir); diganti utuh di bawah `_lock`, tidak dimutasi.
        self._held: dict[str, tuple[Claim, datetime]] = {}

    @property
    def kinds(self) -> frozenset[str]:
        return self._handlers.kinds

    @property
    def handlers(self) -> Handlers:
        return self._handlers

    def budget(self) -> str | None:
        """Alasan tugas LLM menunggu (budget), atau None."""
        return self._budget() if self._budget is not None else None

    @property
    def held(self) -> frozenset[str]:
        """ID tugas yang lease-nya sedang dijaga heartbeat runner ini."""
        with self._lock:
            return frozenset(self._held)

    @property
    def workers(self) -> int:
        return self._workers

    @property
    def free_slots(self) -> int:
        with self._lock:
            return self._workers - self._active

    def close(self, timeout_s: float = STOP_TIMEOUT_S) -> None:
        """Berhenti dengan SATU tenggat bersama untuk semua pekerja (B57): pekerja yang macet
        (thread daemon) ditinggal dengan lease-nya, yang kedaluwarsa dan diambil alih nanti, jadi
        shutdown `taos run` tidak pernah tertahan lebih dari `timeout_s` oleh papan."""
        deadline = time.monotonic() + timeout_s
        self.stop(max(1, int(timeout_s)))
        for thread in self._threads:
            if isinstance(thread, threading.Thread):
                thread.join(max(0.0, deadline - time.monotonic()))
        stuck = sum(1 for t in self._threads if _alive(t))
        if stuck:
            _log.warning("board: %d worker(s) still busy at shutdown; their leases lapse", stuck)
        self._board.close()

    def pause_reason(self) -> str | None:
        """Alasan papan tidak mengklaim apa pun saat ini (mis. kill switch), atau None."""
        if self._pause is None:
            return None
        try:
            return self._pause()
        except Exception:
            _log.exception("board pause check failed")
            return "pause check failed (fail-closed)"

    def tick(self) -> None:
        if self._due():
            self.step()

    def step(self) -> int:
        """Satu putaran: sapu lease dan run basi, lalu klaim sampai slot pekerja penuh.

        Tanpa pekerjaan, putaran hanya membaca state.db (review F8 M2). Jumlah tugas dikirim."""
        self._heartbeat()
        self._board.expire_leases()
        self._board.expire_runs(self._max_run_age)
        if self._paused():
            return 0
        kinds = self._kinds()
        sent = 0
        while self._reserve():
            claim = self._board.claim(self._id, kinds, lease=self._lease, run_id=self._only_run)
            if claim is None:
                self._release()
                break
            if not self._start(claim, f"taos-board-{sent}"):
                break
            sent += 1
        return sent

    def _heartbeat(self) -> None:
        """Perpanjang lease yang jatuh tempo; lease yang hilang tidak dijaga lagi."""
        now = self._clock()
        due = now - self._lease / BEATS_PER_LEASE
        with self._lock:
            pending = [claim for claim, beat in self._held.values() if beat <= due]
        for claim in pending:
            kept = self._board.extend(claim, self._lease, max_age=self._max_run_age)
            with self._lock:
                if claim.task_id not in self._held:
                    continue  # selesai di thread pekerja sementara itu
                if kept:
                    self._held = {**self._held, claim.task_id: (claim, now)}
                else:
                    self._held = {k: v for k, v in self._held.items() if k != claim.task_id}
            if not kept:
                _log.warning("board task %s lost its lease; its result will be dropped",
                             claim.task_id)  # fmt: skip

    def _hold(self, claim: Claim) -> None:
        with self._lock:
            self._held = {**self._held, claim.task_id: (claim, self._clock())}

    def _drop(self, task_id: str) -> None:
        with self._lock:
            self._held = {k: v for k, v in self._held.items() if k != task_id}

    def _start(self, claim: Claim, name: str) -> bool:
        self._threads = [t for t in self._threads if _alive(t)]
        self._hold(claim)
        try:
            self._threads.append(self._spawn(lambda: self._work(claim), name))
        except Exception:
            # Thread tidak bisa dibuat: slot dikembalikan dan tugas kembali `ready` tanpa
            # menghitung percobaan, alih-alih menggantung sampai lease kedaluwarsa.
            _log.exception("board worker for %s could not start", claim.task_id)
            self._drop(claim.task_id)
            self._release()
            self._board.defer(claim, "worker thread could not start", SPAWN_RETRY)
            return False
        return True

    def _kinds(self) -> frozenset[str]:
        kinds = self._handlers.kinds
        reason = self._budget() if self._budget is not None else None
        if reason != self._waiting_reason:
            # Sekali per perubahan, bukan tiap putaran (tanpa spam log).
            if reason:
                _log.warning("board: LLM tasks wait: %s", reason)
            elif self._waiting_reason:
                _log.info("board: LLM budget available again")
            self._waiting_reason = reason
        return kinds - self._handlers.llm_kinds() if reason else kinds

    def _paused(self) -> bool:
        reason = self.pause_reason()
        if reason != self._paused_reason:
            if reason:
                _log.warning("board: paused: %s", reason)
            else:
                _log.info("board: resumed")
            self._paused_reason = reason
        return reason is not None

    def _reserve(self) -> bool:
        with self._lock:
            if self._active >= self._workers:
                return False
            self._active += 1
            return True

    def _release(self) -> None:
        with self._lock:
            self._active -= 1

    def _work(self, claim: Claim) -> None:
        board = Board.open(self._state_db, clock=self._clock, policy=self._policy)
        try:
            execute(board, self._handlers.by_kind[claim.kind], claim, hook=self._hook)
        except Exception:
            _log.exception("board task %s could not be recorded", claim.task_id)
        finally:
            self._drop(claim.task_id)
            board.close()
            self._release()


def execute(
    board: Board, handler: Handler, claim: Claim, *, hook: CompleteHook | None = None
) -> str:
    """Jalankan satu tugas yang sudah diklaim dan catat hasilnya; status ringkas untuk log."""
    try:
        result = handler.run(claim)
    except TaskDeferred as exc:
        board.defer(claim, str(exc), exc.wait)
        return "deferred"
    except TaskFailed as exc:
        _log.warning("board task %s failed: %s", claim.task_id, exc)
        return board.fail(claim, str(exc), permanent=exc.permanent) or "lost"
    except Exception as exc:
        # Pesan bebas bisa memuat apa saja: ke papan hanya nama tipenya (detail di log ber-redaksi).
        _log.exception("board task %s raised", claim.task_id)
        return board.fail(claim, f"unexpected {type(exc).__name__} (see logs)") or "lost"
    if not board.complete(claim, result, hook=hook):
        _log.warning("board task %s finished after losing its lease; result dropped", claim.task_id)
        return "lost"
    return "done"


def _alive(thread: object) -> bool:
    return isinstance(thread, threading.Thread) and thread.is_alive()
