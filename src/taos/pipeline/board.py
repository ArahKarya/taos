"""Papan tugas di state.db (B49, P15): DAG, lease klaim, retry, pemutus sirkuit.

Jaminan:
- Setiap transisi berada dalam satu transaksi `BEGIN IMMEDIATE`; penulis lain menunggu.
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
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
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

    def claim(self, worker: str, kinds: Collection[str], *, lease: timedelta) -> Claim | None:
        """Klaim satu tugas `ready` dari jenis yang dilayani pekerja, menghormati pemutus."""
        if not kinds:
            return None
        now = self._clock()
        marks = ", ".join("?" for _ in kinds)
        with transaction(self._conn):
            # `marks` hanya berisi "?": jenis tugas tetap lewat parameter.
            rows = self._conn.execute(
                "SELECT id, kind FROM pipeline_tasks WHERE status = 'ready'"  # noqa: S608
                f" AND (not_before IS NULL OR not_before <= ?) AND kind IN ({marks})"
                " ORDER BY created_at, rowid LIMIT ?",
                (stamp(now), *sorted(kinds), CANDIDATES),
            ).fetchall()
            refused: set[str] = set()
            for task_id, kind in rows:
                if kind in refused:
                    continue
                token = self._take(str(task_id), str(kind), worker, now + lease, now)
                if token is None:
                    refused.add(str(kind))
                    continue
                return self._claim_view(str(task_id), token)
        return None

    def _take(
        self, task_id: str, kind: str, worker: str, until: datetime, now: datetime
    ) -> str | None:
        current = load_breaker(self._conn, kind)
        allowed, after = brk.admit(current, now)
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

    def complete(self, claim: Claim, result: Mapping[str, object]) -> bool:
        """True bila hasil ini yang tercatat; False bila lease sudah hilang (tidak ada efek)."""
        text = dumps(result)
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
            update_breaker(self._conn, claim.kind, brk.on_success, now)
            settle(self._conn, [claim.task_id], now)
        return True

    def fail(self, claim: Claim, error: str, *, permanent: bool = False) -> str | None:
        """Status baru (`ready` untuk retry, `failed`), atau None bila lease sudah hilang."""
        now = self._clock()
        with transaction(self._conn):
            row = self._conn.execute(
                "SELECT attempts, max_attempts FROM pipeline_tasks"
                " WHERE id = ? AND status = 'claimed' AND lease_token = ?",
                (claim.task_id, claim.token),
            ).fetchone()
            if row is None:
                return None
            give_up = permanent or int(row[0]) >= int(row[1])
            return self._failed(claim.task_id, claim.kind, int(row[0]), error, give_up, now)

    def _failed(  # noqa: PLR0913, PLR0917 - satu transisi, dipakai fail dan expire
        self, task_id: str, kind: str, attempts: int, error: str, give_up: bool, now: datetime
    ) -> str:
        status = "failed" if give_up else "ready"
        retry_at = None if give_up else stamp(now + self._backoff * attempts)
        self._conn.execute(
            "UPDATE pipeline_tasks SET status = ?, error = ?, not_before = ?, lease_token = NULL,"
            " lease_until = NULL, finished_at = ?, updated_at = ? WHERE id = ?",
            (
                status,
                error[:ERROR_MAX],
                retry_at,
                stamp(now) if give_up else None,
                stamp(now),
                task_id,
            ),
        )
        update_breaker(self._conn, kind, partial(_failure, now=now, policy=self._policy), now)
        if give_up:
            settle(self._conn, [task_id], now)
        return status

    def defer(self, claim: Claim, reason: str, delay: timedelta) -> bool:
        """Kembalikan tugas ke `ready` tanpa menghitung percobaan (mis. budget LLM habis)."""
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
            update_breaker(self._conn, claim.kind, brk.on_release, now)
        return True

    def expire_leases(self) -> int:
        """Lease yang lewat dihitung sebagai percobaan gagal (pekerja mati atau macet)."""
        now = self._clock()
        with transaction(self._conn):
            rows = self._conn.execute(
                "SELECT id, kind, attempts, max_attempts, claimed_by FROM pipeline_tasks"
                " WHERE status = 'claimed' AND lease_until < ?",
                (stamp(now),),
            ).fetchall()
            for task_id, kind, attempts, max_attempts, worker in rows:
                error = f"lease expired (worker {worker} did not finish)"
                give_up = int(attempts) >= int(max_attempts)
                self._failed(str(task_id), str(kind), int(attempts), error, give_up, now)
        return len(rows)

    # --- operator -----------------------------------------------------------------------

    def cancel(self, run_id: str) -> int | None:
        """Batalkan tugas terbuka di run ini; None bila run tidak dikenal. Idempoten."""
        now = stamp(self._clock())
        with transaction(self._conn):
            if self._conn.execute(
                "SELECT 1 FROM pipeline_runs WHERE id = ?", (run_id,)
            ).fetchone() is None:  # fmt: skip
                return None
            probes = self._conn.execute(
                "SELECT DISTINCT kind FROM pipeline_tasks WHERE run_id = ? AND status = 'claimed'",
                (run_id,),
            ).fetchall()
            cancelled = self._conn.execute(
                "UPDATE pipeline_tasks SET status = 'cancelled', lease_token = NULL,"
                " lease_until = NULL, error = 'cancelled by operator', finished_at = ?,"
                " updated_at = ? WHERE run_id = ? AND status IN ('pending', 'ready', 'claimed')",
                (now, now, run_id),
            ).rowcount
            self._conn.execute(
                "UPDATE pipeline_runs SET status = 'cancelled', finished_at = ?"
                " WHERE id = ? AND status = 'running'",
                (now, run_id),
            )
            for (kind,) in probes:  # percobaan half-open yang dibatalkan tidak boleh menggantung
                update_breaker(self._conn, str(kind), brk.on_release, self._clock())
        return cancelled


def _failure(
    state: brk.BreakerState, *, now: datetime, policy: brk.BreakerPolicy
) -> brk.BreakerState:
    return brk.on_failure(state, now, policy)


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
