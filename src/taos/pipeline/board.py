"""Papan tugas di state.db (B49, P15): DAG, lease klaim, retry, pemutus sirkuit.

Jaminan:
- Setiap transisi berada dalam satu transaksi `BEGIN IMMEDIATE`; penulis lain menunggu. Putaran
  tanpa pekerjaan hanya membaca (tidak mengunci state.db yang dipakai outbox/scheduler).
- Penyelesaian paling banyak sekali: `complete`/`fail`/`defer` hanya berlaku untuk tugas yang
  masih `claimed` dengan token lease yang sama. Pekerja yang lease-nya kedaluwarsa (lalu tugasnya
  diklaim ulang) atau tugas yang dibatalkan tidak bisa lagi mengubah hasil.
- Lease kedaluwarsa dihitung sebagai percobaan gagal: kembali `ready` bila percobaan masih
  tersisa, selain itu `failed`.
Satu `Board` = satu koneksi; tiap thread memakai `Board` sendiri.
"""

import re
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from taos.journal import db
from taos.journal.db import transaction
from taos.oms.periodic import utcnow
from taos.pipeline import breaker as brk
from taos.pipeline.codec import dumps, loads, stamp
from taos.pipeline.dag import DagError, check_dag
from taos.pipeline.model import Claim, DepResult, TaskSpec
from taos.pipeline.settle import load_breaker, settle, update_breaker

KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
MAX_TASKS = 50
ERROR_MAX = 300
CANDIDATES = 50
DEFAULT_BACKOFF = timedelta(seconds=30)
WRITE_RETRIES = 4
RETRY_BASE_S = 0.1

_Pair = tuple[str, str]
# Dipanggil di dalam transaksi `complete` (lihat `taos.pipeline.notify.proposal_hook`).
CompleteHook = Callable[[sqlite3.Connection, Claim, Mapping[str, object]], None]


class Board:
    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        clock: Callable[[], datetime] = utcnow,
        policy: brk.BreakerPolicy | None = None,
        backoff: timedelta = DEFAULT_BACKOFF,
    ) -> None:
        self._conn = conn
        self._clock = clock
        self._policy = policy or brk.BreakerPolicy()
        self._backoff = backoff

    @classmethod
    def open(
        cls,
        state_db: Path,
        *,
        clock: Callable[[], datetime] = utcnow,
        policy: brk.BreakerPolicy | None = None,
        backoff: timedelta = DEFAULT_BACKOFF,
    ) -> "Board":
        conn = db.open_database(state_db, "state", check_same_thread=False)
        return cls(conn, clock=clock, policy=policy, backoff=backoff)

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    # --- membuat run --------------------------------------------------------------------

    def create_run(self, name: str, specs: Sequence[TaskSpec], *, trigger: str) -> str | None:
        """ID run baru, atau None bila run dengan (nama, pemicu) ini sudah ada (idempoten)."""
        _validate(name, specs)
        payloads = {spec.key: dumps(spec.payload) for spec in specs}
        run_id = f"p-{secrets.token_hex(4)}"
        now = stamp(self._clock())
        with transaction(self._conn):
            inserted = self._conn.execute(
                "INSERT OR IGNORE INTO pipeline_runs (id, name, trigger, status, created_at)"
                " VALUES (?, ?, ?, 'running', ?)",
                (run_id, name, trigger, now),
            )
            if inserted.rowcount != 1:
                return None
            for spec in specs:
                self._insert_task(run_id, spec, payloads[spec.key], now)
            for spec in specs:
                self._conn.executemany(
                    "INSERT INTO pipeline_edges (task_id, depends_on) VALUES (?, ?)",
                    [(f"{run_id}.{spec.key}", f"{run_id}.{dep}") for dep in set(spec.after)],
                )
        return run_id

    def _insert_task(self, run_id: str, spec: TaskSpec, payload: str, now: str) -> None:
        self._conn.execute(
            "INSERT INTO pipeline_tasks (id, run_id, key, kind, payload, status, max_attempts,"
            " tolerate_failed, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"{run_id}.{spec.key}",
                run_id,
                spec.key,
                spec.kind,
                payload,
                "pending" if spec.after else "ready",
                spec.max_attempts,
                int(spec.tolerate_failed),
                now,
                now,
            ),
        )

    # --- klaim dan penyelesaian ---------------------------------------------------------

    def claim(
        self, worker: str, kinds: Collection[str], *, lease: timedelta, run_id: str | None = None
    ) -> Claim | None:
        """Klaim satu tugas `ready` dari jenis yang dilayani pekerja, menghormati pemutus.

        `run_id` membatasi klaim ke satu run (`taos board run --inline` tidak mengerjakan run lain).

        Jenis yang pemutusnya menolak dikeluarkan di SQL (review F8 M1: tidak ada kelaparan), dan
        kunci tulis hanya diambil bila memang ada kandidat (M2: putaran idle hanya membaca).
        """
        now = self._clock()
        allowed = sorted(k for k in kinds if brk.allows(load_breaker(self._conn, k), now))
        if not allowed or not self._candidates(allowed, now, limit=1, run_id=run_id):
            return None
        with transaction(self._conn):
            refused: set[str] = set()
            for task_id, kind in self._candidates(allowed, now, limit=CANDIDATES, run_id=run_id):
                if kind in refused:
                    continue
                token = self._take(task_id, kind, worker, now + lease, now)
                if token is None:
                    refused.add(kind)
                    continue
                return self._claim_view(task_id, token)
        return None

    def _candidates(
        self, kinds: Sequence[str], now: datetime, *, limit: int, run_id: str | None = None
    ) -> list[_Pair]:
        marks = ", ".join("?" for _ in kinds)  # hanya "?": jenis tugas tetap lewat parameter
        rows = self._conn.execute(
            "SELECT id, kind FROM pipeline_tasks WHERE status = 'ready'"  # noqa: S608
            f" AND (not_before IS NULL OR not_before <= ?) AND kind IN ({marks})"
            " AND (? IS NULL OR run_id = ?) ORDER BY created_at, rowid LIMIT ?",
            (stamp(now), *kinds, run_id, run_id, limit),
        ).fetchall()
        return [(str(task_id), str(kind)) for task_id, kind in rows]

    def _take(
        self, task_id: str, kind: str, worker: str, until: datetime, now: datetime
    ) -> str | None:
        allowed, after = brk.admit(load_breaker(self._conn, kind), now, task_id)
        if not allowed:
            return None
        token = uuid.uuid4().hex
        taken = self._conn.execute(
            "UPDATE pipeline_tasks SET status = 'claimed', attempts = attempts + 1,"
            " claimed_by = ?, lease_token = ?, lease_until = ?, updated_at = ?"
            " WHERE id = ? AND status = 'ready'",
            (worker[:80], token, stamp(until), stamp(now), task_id),
        )
        if taken.rowcount != 1:
            return None
        update_breaker(self._conn, kind, lambda _s: after, now)
        return token

    def _claim_view(self, task_id: str, token: str) -> Claim:
        row = self._conn.execute(
            "SELECT t.run_id, r.name, t.key, t.kind, t.payload, t.attempts FROM pipeline_tasks t"
            " JOIN pipeline_runs r ON r.id = t.run_id WHERE t.id = ?",
            (task_id,),
        ).fetchone()
        run_id, name, key, kind, payload, attempts = row
        deps = self._conn.execute(
            "SELECT d.key, d.kind, d.status, d.result FROM pipeline_edges e"
            " JOIN pipeline_tasks d ON d.id = e.depends_on WHERE e.task_id = ? ORDER BY d.rowid",
            (task_id,),
        ).fetchall()
        return Claim(
            task_id=task_id,
            run_id=str(run_id),
            run_name=str(name),
            key=str(key),
            kind=str(kind),
            payload=loads(str(payload)),
            token=token,
            attempt=int(attempts),
            deps=tuple(DepResult(str(k), str(c), str(s), loads(r)) for k, c, s, r in deps),
        )

    def complete(
        self, claim: Claim, result: Mapping[str, object], *, hook: CompleteHook | None = None
    ) -> bool:
        """True bila hasil ini yang tercatat; False bila lease sudah hilang (tidak ada efek).

        `hook` berjalan DI DALAM transaksi penyelesaian (mis. antrian notifikasi usulan): hasil
        dan efek susulannya tercatat bersama atau tidak sama sekali (review F8 M3).
        """
        text = dumps(result)
        return _retrying(lambda: self._complete(claim, text, result, hook))

    def _complete(
        self, claim: Claim, text: str, result: Mapping[str, object], hook: CompleteHook | None
    ) -> bool:
        now = self._clock()
        with transaction(self._conn):
            done = self._conn.execute(
                "UPDATE pipeline_tasks SET status = 'done', result = ?, error = '',"
                " lease_token = NULL, lease_until = NULL, finished_at = ?, updated_at = ?"
                " WHERE id = ? AND status = 'claimed' AND lease_token = ?",
                (text, stamp(now), stamp(now), claim.task_id, claim.token),
            )
            if done.rowcount != 1:
                return False
            update_breaker(self._conn, claim.kind, partial(_success, task=claim.task_id), now)
            if hook is not None:
                hook(self._conn, claim, result)
            settle(self._conn, [claim.task_id], now)
        return True

    def fail(self, claim: Claim, error: str, *, permanent: bool = False) -> str | None:
        """Status baru (`ready` untuk retry, `failed`), atau None bila lease sudah hilang.

        Kegagalan permanen (payload/input salah) tidak dihitung pemutus: itu bukan gejala
        layanan yang sakit."""
        return _retrying(lambda: self._fail(claim, error, permanent))

    def _fail(self, claim: Claim, error: str, permanent: bool) -> str | None:
        now = self._clock()
        with transaction(self._conn):
            row = self._conn.execute(
                "SELECT attempts, max_attempts FROM pipeline_tasks"
                " WHERE id = ? AND status = 'claimed' AND lease_token = ?",
                (claim.task_id, claim.token),
            ).fetchone()
            if row is None:
                return None
            failure = _Failure(claim.task_id, claim.kind, int(row[0]), error, permanent)
            return self._failed(failure, give_up=permanent or int(row[0]) >= int(row[1]), now=now)

    def _failed(self, failure: "_Failure", *, give_up: bool, now: datetime) -> str:
        status = "failed" if give_up else "ready"
        retry_at = None if give_up else stamp(now + self._backoff * failure.attempts)
        self._conn.execute(
            "UPDATE pipeline_tasks SET status = ?, error = ?, not_before = ?, lease_token = NULL,"
            " lease_until = NULL, finished_at = ?, updated_at = ? WHERE id = ?",
            (status, failure.error[:ERROR_MAX], retry_at, stamp(now) if give_up else None,
             stamp(now), failure.task_id),
        )  # fmt: skip
        if failure.permanent:
            update_breaker(self._conn, failure.kind, partial(_release, task=failure.task_id), now)
        else:
            change = partial(_failure, now=now, policy=self._policy, task=failure.task_id)
            update_breaker(self._conn, failure.kind, change, now)
        if give_up:
            settle(self._conn, [failure.task_id], now)
        return status

    def defer(self, claim: Claim, reason: str, delay: timedelta) -> bool:
        """Kembalikan tugas ke `ready` tanpa menghitung percobaan (mis. budget LLM habis)."""
        return _retrying(lambda: self._defer(claim, reason, delay))

    def _defer(self, claim: Claim, reason: str, delay: timedelta) -> bool:
        now = self._clock()
        with transaction(self._conn):
            moved = self._conn.execute(
                "UPDATE pipeline_tasks SET status = 'ready', attempts = MAX(attempts - 1, 0),"
                " error = ?, not_before = ?, lease_token = NULL, lease_until = NULL,"
                " claimed_by = NULL, updated_at = ?"
                " WHERE id = ? AND status = 'claimed' AND lease_token = ?",
                (reason[:ERROR_MAX], stamp(now + delay), stamp(now), claim.task_id, claim.token),
            )
            if moved.rowcount != 1:
                return False
            update_breaker(self._conn, claim.kind, partial(_release, task=claim.task_id), now)
        return True

    def extend(self, claim: Claim, lease: timedelta, *, max_age: timedelta) -> bool:
        """Heartbeat: perpanjang lease yang MASIH dipegang (token sama), tanpa menggantinya.

        Ditolak (False) bila tugas tidak lagi `claimed` dengan token ini, lease-nya sudah lewat
        (walau belum disapu: lease yang hilang tidak dihidupkan lagi), atau run-nya tidak berjalan.
        Perpanjangan tidak pernah melewati `created_at` run + `max_age`, batas yang sama dengan
        `expire_runs`; tugas yang macet selamanya tetap berakhir."""
        return _retrying(lambda: self._extend(claim, lease, max_age))

    def _extend(self, claim: Claim, lease: timedelta, max_age: timedelta) -> bool:
        now = self._clock()
        with transaction(self._conn):
            row = self._conn.execute(
                "SELECT r.created_at, t.lease_until FROM pipeline_tasks t"
                " JOIN pipeline_runs r ON r.id = t.run_id WHERE t.id = ? AND t.status = 'claimed'"
                " AND t.lease_token = ? AND t.lease_until >= ? AND r.status = 'running'",
                (claim.task_id, claim.token, stamp(now)),
            ).fetchone()
            if row is None:
                return False
            until = min(now + lease, datetime.fromisoformat(str(row[0])) + max_age)
            if until <= now:
                return False
            if stamp(until) > str(row[1]):  # tidak pernah memperpendek lease
                self._conn.execute(
                    "UPDATE pipeline_tasks SET lease_until = ?, updated_at = ?"
                    " WHERE id = ? AND status = 'claimed' AND lease_token = ?",
                    (stamp(until), stamp(now), claim.task_id, claim.token),
                )
        return True

    # --- penyapuan (dipanggil runner tiap putaran; hanya membaca bila tidak ada kerja) ----

    def expire_leases(self) -> int:
        """Lease yang lewat dihitung sebagai percobaan gagal (pekerja mati atau macet)."""
        now = self._clock()
        query = (
            "SELECT id, kind, attempts, max_attempts, claimed_by FROM pipeline_tasks"
            " WHERE status = 'claimed' AND lease_until < ?"
        )
        if not self._conn.execute(query, (stamp(now),)).fetchall():
            return 0
        with transaction(self._conn):
            rows = self._conn.execute(query, (stamp(now),)).fetchall()
            for task_id, kind, attempts, max_attempts, worker in rows:
                error = f"lease expired (worker {worker} did not finish)"
                failure = _Failure(str(task_id), str(kind), int(attempts), error, False)
                self._failed(failure, give_up=int(attempts) >= int(max_attempts), now=now)
        return len(rows)

    def expire_runs(self, max_age: timedelta) -> int:
        """Run yang masih terbuka setelah `max_age` ditutup `failed` (tugasnya dibatalkan)."""
        now = self._clock()
        query = "SELECT id FROM pipeline_runs WHERE status = 'running' AND created_at < ?"
        cutoff = stamp(now - max_age)
        if not self._conn.execute(query, (cutoff,)).fetchall():
            return 0
        hours = int(max_age.total_seconds() // 3600)
        with transaction(self._conn):
            stale = [str(r[0]) for r in self._conn.execute(query, (cutoff,)).fetchall()]
            for run_id in stale:
                self._close_run(run_id, f"run older than {hours} h; closed", "failed", now)
        return len(stale)

    # --- operator -----------------------------------------------------------------------

    def cancel(self, run_id: str) -> int | None:
        """Batalkan tugas terbuka di run ini; None bila run tidak dikenal. Idempoten."""
        now = self._clock()
        with transaction(self._conn):
            if self._conn.execute(
                "SELECT 1 FROM pipeline_runs WHERE id = ?", (run_id,)
            ).fetchone() is None:  # fmt: skip
                return None
            return self._close_run(run_id, "cancelled by operator", "cancelled", now)

    def _close_run(self, run_id: str, reason: str, status: str, now: datetime) -> int:
        claimed = self._conn.execute(
            "SELECT id, kind FROM pipeline_tasks WHERE run_id = ? AND status = 'claimed'",
            (run_id,),
        ).fetchall()
        cancelled = self._conn.execute(
            "UPDATE pipeline_tasks SET status = 'cancelled', lease_token = NULL,"
            " lease_until = NULL, error = ?, finished_at = ?, updated_at = ?"
            " WHERE run_id = ? AND status IN ('pending', 'ready', 'claimed')",
            (reason, stamp(now), stamp(now), run_id),
        ).rowcount
        self._conn.execute(
            "UPDATE pipeline_runs SET status = ?, finished_at = ?"
            " WHERE id = ? AND status = 'running'",
            (status, stamp(now), run_id),
        )
        for task_id, kind in claimed:  # hanya percobaan milik run ini yang dilepas
            update_breaker(self._conn, str(kind), partial(_release, task=str(task_id)), now)
        return cancelled


@dataclass(frozen=True)
class _Failure:
    task_id: str
    kind: str
    attempts: int
    error: str
    permanent: bool


def _success(state: brk.BreakerState, *, task: str) -> brk.BreakerState:
    return brk.on_success(state, task)


def _release(state: brk.BreakerState, *, task: str) -> brk.BreakerState:
    return brk.on_release(state, task)


def _failure(
    state: brk.BreakerState, *, now: datetime, policy: brk.BreakerPolicy, task: str
) -> brk.BreakerState:
    return brk.on_failure(state, now, policy, task)


def _retrying[T](write: Callable[[], T]) -> T:
    """Tulis dengan retry singkat bila state.db sibuk melewati busy_timeout (review F8 M2):
    hasil yang sudah dihitung (mis. panggilan LLM) tidak boleh hilang karena kunci sesaat."""
    for attempt in range(WRITE_RETRIES - 1):
        try:
            return write()
        except sqlite3.OperationalError as exc:
            text = str(exc).lower()
            if "locked" not in text and "busy" not in text:
                raise
            time.sleep(RETRY_BASE_S * 2**attempt)
    return write()


def _validate(name: str, specs: Sequence[TaskSpec]) -> None:
    if not NAME.fullmatch(name):
        raise DagError(f"pipeline name {name!r} must match {NAME.pattern}")
    if not specs:
        raise DagError("a pipeline needs at least one task")
    if len(specs) > MAX_TASKS:
        raise DagError(f"a pipeline may have at most {MAX_TASKS} tasks")
    keys = [spec.key for spec in specs]
    bad = [k for k in keys if not KEY.fullmatch(k)]
    if bad:
        raise DagError(f"task keys must match {KEY.pattern}: {', '.join(bad)}")
    if len(set(keys)) != len(keys):
        raise DagError("task keys must be unique within a pipeline")
    check_dag({spec.key: spec.after for spec in specs})
