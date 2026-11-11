"""Log keputusan signer (`signer/signer.db`): satu baris per permintaan tanda tangan.

Tidak pernah menyimpan kunci, tanda tangan, atau transaksi; hanya hash pesan. Batas harian
dihitung ulang dari tabel ini, jadi bertahan saat signer restart.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from taos.journal import db
from taos.journal.db import Migration

Decision = Literal["signed", "rejected"]
_MAX_REASON = 300

MIGRATIONS = (
    Migration(
        1,
        "signer_decisions",
        """
        CREATE TABLE signer_decisions (
            id             INTEGER PRIMARY KEY,
            decided_at     TEXT NOT NULL,
            utc_day        TEXT NOT NULL,
            purpose        TEXT,
            input_mint     TEXT,
            output_mint    TEXT,
            in_amount      TEXT,
            in_amount_units TEXT,
            min_out_amount TEXT,
            decision       TEXT NOT NULL CHECK (decision IN ('signed', 'rejected')),
            reason         TEXT NOT NULL,
            message_hash   TEXT
        );
        CREATE INDEX signer_decisions_daily
            ON signer_decisions (input_mint, utc_day, decision);
        """,
    ),
)


@dataclass(frozen=True)
class DecisionRecord:
    decided_at: datetime  # UTC
    decision: Decision
    reason: str
    purpose: str | None = None
    input_mint: str | None = None
    output_mint: str | None = None
    in_amount: Decimal | None = None  # unit token; hanya diisi untuk yang ditandatangani
    in_amount_units: str | None = None  # unit terkecil, seperti dinyatakan klien
    min_out_amount: str | None = None  # unit terkecil, seperti dinyatakan klien
    message_hash: str | None = None


class SignerLedger:
    """Dipakai satu thread pada satu waktu (service memegang lock)."""

    def __init__(self, path: Path) -> None:
        conn = db.connect(path, check_same_thread=False)
        try:
            db.apply_migrations(conn, list(MIGRATIONS))
        except BaseException:
            conn.close()
            raise
        path.chmod(0o600)
        self._conn = conn

    def close(self) -> None:
        self._conn.close()

    def record(self, rec: DecisionRecord) -> None:
        self._conn.execute(
            "INSERT INTO signer_decisions (decided_at, utc_day, purpose, input_mint, output_mint,"
            " in_amount, in_amount_units, min_out_amount, decision, reason, message_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rec.decided_at.isoformat(),
                rec.decided_at.date().isoformat(),
                rec.purpose,
                rec.input_mint,
                rec.output_mint,
                None if rec.in_amount is None else format(rec.in_amount, "f"),
                rec.in_amount_units,
                rec.min_out_amount,
                rec.decision,
                rec.reason[:_MAX_REASON],
                rec.message_hash,
            ),
        )

    def signed_on(self, input_mint: str, utc_day: str) -> Decimal:
        """Jumlah masuk yang sudah ditandatangani untuk mint itu pada hari UTC itu."""
        rows = self._conn.execute(
            "SELECT in_amount FROM signer_decisions"
            " WHERE input_mint = ? AND utc_day = ? AND decision = 'signed'",
            (input_mint, utc_day),
        ).fetchall()
        return sum((Decimal(str(row[0])) for row in rows), Decimal(0))

    def rows(self) -> list[sqlite3.Row]:
        """Semua baris (untuk test/diagnosa)."""
        self._conn.row_factory = sqlite3.Row
        try:
            return self._conn.execute("SELECT * FROM signer_decisions ORDER BY id").fetchall()
        finally:
            self._conn.row_factory = None
