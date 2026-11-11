"""Cek ulang fill Solana di commitment `finalized` (review keamanan #130, sisa butir 3).

Venue mencatat fill begitu transaksi `confirmed` (latensi rendah untuk stop guardian). Blok
confirmed sangat jarang dibatalkan fork, tetapi bila itu terjadi fill di journal tidak pernah ada.
Pemeriksaan ini dijalankan venue pada setiap `fetch_fills` (sync OMS dan rekonsiliasi 60 detik)
untuk setiap fill yang belum dicek:

- transaksi ditemukan di finalized tanpa error, di slot yang sama dengan fill -> `finalized`;
- ditemukan di finalized dengan error, atau di slot lain (byte sama mendarat di fork lain dengan
  keadaan berbeda) -> `suspect`;
- tidak ditemukan, dan slot finalized sudah >= `margin_slots` di atas slot fill -> `suspect`
  (normalnya finalized tertinggal ~32 slot; margin default 150 slot ~ 1 menit);
- selain itu -> tunggu (tidak ada keputusan).

`suspect` TIDAK mengubah posisi journal: venue hanya menandai baris dan memberi tahu operator
(outbox Telegram), karena koreksi otomatis atas dasar satu pengamatan RPC lebih berbahaya daripada
selisih yang terlihat di rekonsiliasi saldo. Slot fill 0 = fill dari `taos dex resolve` (slot
tidak diketahui): hanya dicek keberadaan dan error-nya.
"""

import json
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from taos.venues.solana_codec import malformed
from taos.venues.solana_rpc import Commitment

Json = dict[str, object]
FINALIZED: Commitment = "finalized"
DEFAULT_MARGIN_SLOTS = 150


class FinalityRpc(Protocol):
    def slot(self, commitment: Commitment | None = None) -> int: ...

    def get_transaction(
        self, signature: str, commitment: Commitment | None = None
    ) -> Json | None: ...


@dataclass(frozen=True)
class FinalityVerdict:
    finality: Literal["finalized", "suspect"]
    note: str = ""


def check_finality(
    rpc: FinalityRpc, signature: str, recorded_slot: int, *, margin_slots: int
) -> FinalityVerdict | None:
    """Keputusan untuk satu fill, atau None bila belum bisa diputuskan."""
    tx = rpc.get_transaction(signature, FINALIZED)
    if tx is not None:
        return _from_finalized(tx, recorded_slot)
    current = rpc.slot(FINALIZED)
    gap = current - recorded_slot
    if gap < margin_slots:
        return None
    return FinalityVerdict("suspect", f"not found at finalized {gap} slots after slot"
                                      f" {recorded_slot} (fork drop?)")  # fmt: skip


def _from_finalized(tx: Json, recorded_slot: int) -> FinalityVerdict:
    meta, slot = tx.get("meta"), tx.get("slot")
    if not isinstance(meta, dict) or not isinstance(slot, int) or isinstance(slot, bool):
        raise malformed("finalized transaction without meta/slot")
    err = cast("Json", meta).get("err")
    if err is not None:
        detail = json.dumps(err, sort_keys=True, default=str)
        return FinalityVerdict("suspect", f"finalized with error {detail}")
    if recorded_slot and slot != recorded_slot:
        return FinalityVerdict("suspect", f"finalized at slot {slot}, fill recorded at slot"
                                          f" {recorded_slot}")  # fmt: skip
    return FinalityVerdict("finalized")
