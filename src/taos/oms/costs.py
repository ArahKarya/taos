"""Biaya LLM di `llm_costs` (trades.db): sumber R17 dan alokasi biaya ke strategi/sinyal.

Setiap panggilan model dari sesi yang memegang runtime trading dicatat di sini (FR-EVAL-03),
dengan strategi dan sinyalnya jika sesi itu milik strategi. R17 membaca total hari ini (hari
trading WIB, sama dengan R15).
"""

import sqlite3
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

from taos.journal.decimal_codec import from_db, to_db
from taos.oms.journal import WIB
from taos.oms.oms import Oms

_ZERO = Decimal(0)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class LlmCostLedger:
    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        lock: threading.RLock,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._conn = connection
        self._lock = lock
        self._clock = clock

    @classmethod
    def for_oms(cls, oms: Oms, *, clock: Callable[[], datetime] = _utcnow) -> "LlmCostLedger":
        """Ledger di koneksi journal OMS, diserialkan dengan lock profil yang sama."""
        return cls(oms.journal.connection, lock=oms.lock, clock=clock)

    def record(  # noqa: PLR0913 - mencerminkan kolom llm_costs, semua keyword-only
        self,
        *,
        session_id: str,
        model: str,
        task: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: Decimal,
        priced: bool,
        strategy_id: str | None = None,
        signal_id: str | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO llm_costs (id, session_id, strategy_id, signal_id, model, task,"
                " input_tokens, output_tokens, cost_usd, priced, at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex,
                    session_id,
                    strategy_id,
                    signal_id,
                    model,
                    task,
                    input_tokens,
                    output_tokens,
                    to_db(cost_usd),
                    int(priced),
                    self._clock().isoformat(),
                ),
            )

    def today(self) -> tuple[Decimal, bool]:
        """(biaya yang dihargai hari ini, ada pemakaian tanpa harga hari ini) untuk R17."""
        local = self._clock() + WIB
        start = (local.replace(hour=0, minute=0, second=0, microsecond=0) - WIB).isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT cost_usd, priced FROM llm_costs WHERE at >= ?", (start,)
            ).fetchall()
        total = sum((from_db(cost) for cost, priced in rows if priced), _ZERO)
        return total, any(not priced for _cost, priced in rows)
