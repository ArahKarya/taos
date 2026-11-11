"""Gerbang proteksi sebelum order pembuka (F6L-3, B40) untuk venue dengan dead-man switch.

Venue `cancel_on_disconnect` (Hyperliquid `scheduleCancel`) bisa membatalkan stop proteksi tanpa
sepengetahuan OMS. Sebelum order pembuka dikirim, OMS menjalankan sync penuh (yang memasang ulang
stop hilang di harga stop journal), lalu modul ini memastikan setiap posisi native punya stop
yang terkonfirmasi hidup di venue SELAMA sync itu. Tak terbukti = order pembuka ditolak.

Konsekuensi yang disengaja:
- Satu simbol tanpa stop terverifikasi menahan order pembuka di SEMUA simbol venue itu (risiko
  akun, bukan per simbol; posisi telanjang lebih dulu harus diselesaikan).
- Setiap order pembuka di venue ini membayar satu sync penuh (fill, event perps, status setiap
  order aktif), dan Risk Engine dinilai dua kali: sebelum sync (penolakan murah tanpa panggilan
  venue) dan sesudahnya (state terbaru).
- Penolakan gerbang tidak memicu cooldown transient, supaya penutupan posisi yang kehilangan
  stop tidak ikut tertahan.
"""

from collections.abc import Callable, Collection

from taos.domain.types import Position
from taos.oms.journal import OmsJournal


def unprotected_symbol(
    journal: OmsJournal,
    venue: str,
    live: Collection[str],
    stop_matches: Callable[[Position], bool],
) -> str | None:
    """Alasan penolakan untuk posisi pertama tanpa stop hidup (`live` = cid terkonfirmasi)."""
    for position in journal.positions():
        if position.venue != venue or position.qty == 0:
            continue
        if position.stop_mode == "guardian":
            continue  # dijaga stop guardian dari feed harga, bukan order venue
        stop_id = journal.stop_order_id(position.venue, position.symbol)
        record = journal.order(stop_id) if stop_id else None
        verified = record is not None and record.client_order_id in live
        if not verified or not stop_matches(position):
            return f"{position.symbol} has no verified live protective stop at the venue"
    return None
