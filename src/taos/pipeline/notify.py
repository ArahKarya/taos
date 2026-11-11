"""Notifikasi Telegram saat usulan sintesis siap (level `trades`), tepat sekali per tugas.

Pesan diantrikan di DALAM transaksi `Board.complete` (hook), jadi tugas `done` dan baris outbox
tercatat bersama: crash di antara keduanya tidak bisa menghilangkan usulan (review F8 M3).
"""

import sqlite3
from collections.abc import Mapping, Sequence

from taos.gateway.outbox import enqueue
from taos.oms.periodic import utcnow
from taos.pipeline.board import CompleteHook
from taos.pipeline.codec import stamp
from taos.pipeline.model import Claim
from taos.pipeline.payloads import SYNTHESIS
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


def proposal_hook(recipients: Sequence[int]) -> CompleteHook:
    """Hook `complete` untuk tugas sintesis: tandai `notified_at` dan antrikan pesan."""

    def hook(conn: sqlite3.Connection, claim: Claim, result: Mapping[str, object]) -> None:
        if claim.kind == SYNTHESIS and recipients:
            queue_in_transaction(conn, claim.task_id, recipients, proposal_text(claim, result))

    return hook


def queue_in_transaction(
    conn: sqlite3.Connection, task_id: str, recipients: Sequence[int], text: str
) -> bool:
    """Dipanggil di dalam transaksi pemanggil; False bila tugas ini sudah pernah dinotifikasi."""
    marked = conn.execute(
        "UPDATE pipeline_tasks SET notified_at = ? WHERE id = ? AND notified_at IS NULL",
        (stamp(utcnow()), task_id),
    )
    if marked.rowcount != 1:
        return False
    enqueue(conn, recipients, [text])
    return True
