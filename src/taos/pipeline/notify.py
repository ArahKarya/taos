"""Notifikasi Telegram saat usulan sintesis siap (level `trades`), tepat sekali per tugas."""

import sqlite3
from collections.abc import Mapping, Sequence

from taos.gateway.outbox import enqueue
from taos.journal.db import transaction
from taos.oms.periodic import utcnow
from taos.pipeline.codec import stamp
from taos.pipeline.model import Claim
from taos.pipeline.synthesis import LABEL

TEXT_MAX = 1800


def proposal_text(claim: Claim, result: Mapping[str, object]) -> str:
    proposal = str(result.get("proposal", "")).strip()
    return "\n".join([
        f"🧭 Pipeline {claim.run_name} ({claim.run_id}) — {LABEL.upper()}",
        proposal[:TEXT_MAX],
        "Ini usulan, bukan order: tidak ada yang dieksekusi. Order tetap hanya lewat Risk Engine"
        " → OMS.",
        f"Detail: taos board show {claim.run_id}",
    ])  # fmt: skip


def queue_once(
    conn: sqlite3.Connection, task_id: str, recipients: Sequence[int], text: str
) -> bool:
    """Tandai tugas sudah dinotifikasi dan antrikan pesan dalam satu transaksi."""
    if not recipients:
        return False
    with transaction(conn):
        marked = conn.execute(
            "UPDATE pipeline_tasks SET notified_at = ? WHERE id = ? AND notified_at IS NULL",
            (stamp(utcnow()), task_id),
        )
        if marked.rowcount != 1:
            return False
        enqueue(conn, recipients, [text])
    return True
