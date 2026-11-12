"""Sub-budget harian webhook (B54, review M2): membatasi kerusakan bila rahasia bocor.

Terpisah dari budget LLM harian (NFR-11, yang tetap berlaku): pemegang rahasia paling banyak
memicu `max_wakes_per_day` giliran agent dan `max_pipeline_runs_per_day` run pipeline per hari
UTC. Reservasi atomik (satu transaksi SQLite); reservasi yang tidak terpakai dikembalikan.
"""

import threading
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from taos.journal import db
from taos.journal.db import transaction

Kind = Literal["wake", "pipeline"]


def _utcnow() -> datetime:
    return datetime.now(UTC)


class WebhookBudget:
    def __init__(
        self,
        state_db: Path,
        *,
        wakes_per_day: int,
        pipelines_per_day: int,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._state_db = state_db
        self._limits: dict[Kind, int] = {"wake": wakes_per_day, "pipeline": pipelines_per_day}
        self._clock = clock
        self._lock = threading.Lock()  # server webhook multi-thread; satu penulis sekaligus
        with closing(db.open_database(state_db, "state")):
            pass  # migrasi tabel `webhook_usage` sebelum permintaan pertama

    def _day(self) -> str:
        return self._clock().astimezone(UTC).date().isoformat()

    def used(self, kind: Kind) -> int:
        with closing(db.connect(self._state_db)) as conn:
            row = conn.execute(
                "SELECT used FROM webhook_usage WHERE day = ? AND kind = ?", (self._day(), kind)
            ).fetchone()
        return int(row[0]) if row is not None else 0

    def reserve(self, kind: Kind) -> bool:
        """Ambil satu jatah; False bila jatah hari ini habis."""
        day = self._day()
        with self._lock, closing(db.connect(self._state_db)) as conn, transaction(conn):
            row = conn.execute(
                "SELECT used FROM webhook_usage WHERE day = ? AND kind = ?", (day, kind)
            ).fetchone()
            used = int(row[0]) if row is not None else 0
            if used >= self._limits[kind]:
                return False
            conn.execute(
                "INSERT INTO webhook_usage (day, kind, used) VALUES (?, ?, 1)"
                " ON CONFLICT (day, kind) DO UPDATE SET used = used + 1",
                (day, kind),
            )
            return True

    def refund(self, kind: Kind) -> None:
        """Kembalikan jatah yang tidak terpakai (aksi tidak terjadi); tidak pernah negatif."""
        with self._lock, closing(db.connect(self._state_db)) as conn, transaction(conn):
            conn.execute(
                "UPDATE webhook_usage SET used = used - 1 WHERE day = ? AND kind = ? AND used > 0",
                (self._day(), kind),
            )
