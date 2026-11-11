"""Pekerja papan di daemon (`taos run`): klaim tugas `ready`, jalankan lewat handler terdaftar.

- Satu thread Periodic mengklaim; tiap tugas dikerjakan di thread sendiri dengan koneksi
  state.db sendiri (paling banyak `workers` sekaligus).
- Budget LLM habis → jenis tugas ber-LLM tidak diklaim sama sekali (tugas menunggu `ready`,
  tanpa spam kegagalan). Handler yang menemukan budget habis di tengah jalan menunda tugasnya.
- Lease kedaluwarsa disapu tiap putaran sebelum klaim baru.
"""

import logging
import os
import socket
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path

from taos.oms.periodic import Periodic, utcnow
from taos.pipeline.board import Board
from taos.pipeline.breaker import BreakerPolicy
from taos.pipeline.handlers import Handler, Handlers, TaskDeferred, TaskFailed
from taos.pipeline.model import Claim

_log = logging.getLogger("taos.pipeline")
STOP_TIMEOUT_S = 10

Budget = Callable[[], str | None]
OnDone = Callable[[Board, Claim, Mapping[str, object]], None]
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
        on_done: OnDone | None = None,
        policy: BreakerPolicy | None = None,
        clock: Callable[[], datetime] = utcnow,
        spawn: Spawn | None = None,
    ) -> None:
        super().__init__("taos-board", interval_s=interval_s, clock=clock)
        self._state_db = state_db
        self._handlers = handlers
        self._lease = lease
        self._workers = max(1, workers)
        self._budget = budget
        self._on_done = on_done
        self._policy = policy
        self._spawn: Spawn = spawn or _thread
        self._board = Board.open(state_db, clock=clock, policy=policy)
        self._lock = threading.Lock()
        self._active = 0
        self._threads: list[object] = []
        self._waiting_reason: str | None = None
        self._id = worker_id()

    @property
    def kinds(self) -> frozenset[str]:
        return self._handlers.kinds

    def close(self) -> None:
        self.stop(STOP_TIMEOUT_S)
        for thread in self._threads:
            if isinstance(thread, threading.Thread):
                thread.join(STOP_TIMEOUT_S)
        self._board.close()

    def tick(self) -> None:
        if self._due():
            self.step()

    def step(self) -> int:
        """Satu putaran: sapu lease, lalu klaim sampai slot pekerja penuh. Jumlah yang dikirim."""
        self._board.expire_leases()
        kinds = self._kinds()
        sent = 0
        while self._reserve():
            claim = self._board.claim(self._id, kinds, lease=self._lease)
            if claim is None:
                self._release()
                break
            self._threads = [t for t in self._threads if _alive(t)]
            self._threads.append(self._spawn(lambda c=claim: self._work(c), f"taos-board-{sent}"))
            sent += 1
        return sent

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
            execute(board, self._handlers.by_kind[claim.kind], claim, self._on_done)
        except Exception:
            _log.exception("board task %s could not be recorded", claim.task_id)
        finally:
            board.close()
            self._release()


def execute(board: Board, handler: Handler, claim: Claim, on_done: OnDone | None = None) -> str:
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
    if not board.complete(claim, result):
        _log.warning("board task %s finished after losing its lease; result dropped", claim.task_id)
        return "lost"
    if on_done is not None:
        try:
            on_done(board, claim, result)
        except Exception:
            _log.exception("board follow-up for %s failed", claim.task_id)
    return "done"


def _alive(thread: object) -> bool:
    return isinstance(thread, threading.Thread) and thread.is_alive()
