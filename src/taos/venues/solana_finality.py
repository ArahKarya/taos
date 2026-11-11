"""Cek ulang fill Solana di commitment `finalized` (review keamanan #130, sisa butir 3).

Venue mencatat fill begitu transaksi `confirmed` (latensi rendah untuk stop guardian). Blok
confirmed sangat jarang dibatalkan fork, tetapi bila itu terjadi fill di journal tidak pernah ada.
Venue menjalankan pemeriksaan ini di `fetch_fills` (sinkron OMS, di bawah lock OMS), jadi
biayanya dibatasi: paling banyak `FINALITY_BATCH` baris per panggilan (terlama dulu) dan
berhenti pada error RPC transient pertama (RPC mati = satu panggilan gagal, bukan N).

Satu pengamatan (`observe`) per baris per panggilan:
- `finalized`: ditemukan di finalized tanpa error, di slot yang sama (slot 0 = fill dari
  `taos dex resolve`, slot tidak diketahui: slot tidak dibandingkan);
- `bad`: ditemukan dengan error, atau di slot lain (byte sama mendarat di fork lain);
- `missing`: tidak ditemukan dan slot finalized >= `margin_slots` di atas slot fill;
- `absent`: tidak ditemukan pada baris yang tidak bisa dinilai "hilang" (slot 0, atau fill lebih
  tua dari `max_age`: RPC yang memangkas riwayat juga menjawab null);
- `wait`: belum bisa diputuskan.

Transisi (`next_state`): `missing` dua kali (dua panggilan terpisah) atau `bad` sekali =>
`suspect`. `absent` `MAX_MISSES` kali => `unverified` (tanpa peringatan). `suspect` dicek ulang
sampai `MAX_MISSES` pengamatan dan kembali `finalized` bila transaksinya muncul. `suspect` TIDAK
mengubah posisi journal: venue memberi tahu operator, penanda `finality_alerted` di tabel membuat
peringatan yang gagal dikirim diulang dan tidak hilang saat restart.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol, cast

from taos.venues.base import VenueError
from taos.venues.solana_codec import malformed
from taos.venues.solana_rpc import Commitment
from taos.venues.solana_swaps import Finality, SwapRow, SwapStore

Json = dict[str, object]
_log = logging.getLogger("taos.venues.solana")
FINALIZED: Commitment = "finalized"
DEFAULT_MARGIN_SLOTS = 150
DEFAULT_MAX_AGE = timedelta(hours=1)
FINALITY_BATCH = 5
SUSPECT_AFTER = 2
MAX_MISSES = 5
ObservationKind = Literal["finalized", "bad", "missing", "absent", "wait"]


class FinalityRpc(Protocol):
    def slot(self, commitment: Commitment | None = None) -> int: ...

    def get_transaction(
        self, signature: str, commitment: Commitment | None = None
    ) -> Json | None: ...


@dataclass(frozen=True)
class Observation:
    kind: ObservationKind
    note: str = ""


@dataclass(frozen=True)
class FinalityState:
    finality: Finality
    misses: int
    note: str = ""


def observe(
    rpc: FinalityRpc, signature: str, recorded_slot: int, *, margin_slots: int, judge_missing: bool
) -> Observation:
    tx = rpc.get_transaction(signature, FINALIZED)
    if tx is not None:
        return _from_finalized(tx, recorded_slot)
    if not judge_missing or recorded_slot == 0:
        return Observation("absent")
    gap = rpc.slot(FINALIZED) - recorded_slot
    if gap < margin_slots:
        return Observation("wait")
    return Observation("missing", f"not found at finalized {gap} slots after slot"
                                  f" {recorded_slot} (fork drop?)")  # fmt: skip


def next_state(current: Finality, misses: int, seen: Observation) -> FinalityState:
    if seen.kind == "wait":
        return FinalityState(current, misses)
    if seen.kind == "finalized":
        return FinalityState("finalized", misses)
    count = misses + 1
    if seen.kind == "bad" or current == "suspect":
        return FinalityState("suspect", count, seen.note)
    if seen.kind == "missing":
        return FinalityState("suspect" if count >= SUSPECT_AFTER else "unchecked", count, seen.note)
    return FinalityState("unverified" if count >= MAX_MISSES else "unchecked", count,
                         "not verifiable at finalized" if count >= MAX_MISSES else "")  # fmt: skip


class FinalityChecker:
    """Satu putaran terbatas per `fetch_fills` (lihat docstring modul)."""

    def __init__(  # noqa: PLR0913 - keyword-only, bagian-bagian venue
        self,
        venue: str,
        *,
        rpc: FinalityRpc,
        store: SwapStore,
        clock: Callable[[], datetime],
        notify: Callable[[str], None] | None,
        margin_slots: int = DEFAULT_MARGIN_SLOTS,
        max_age: timedelta = DEFAULT_MAX_AGE,
    ) -> None:
        self._venue, self._rpc, self._store = venue, rpc, store
        self._clock, self._notify = clock, notify
        self._margin, self._max_age = margin_slots, max_age

    def run(self) -> None:
        for row in self._store.finality_candidates(FINALITY_BATCH, MAX_MISSES):
            current = self._alert(row) if row.finality == "suspect" else row
            if current.finality == "suspect" and current.finality_misses >= MAX_MISSES:
                continue  # hanya peringatan yang tertunda
            try:
                seen = self._observe(current)
            except VenueError as exc:
                _log.warning("finality of swap %s unavailable: %s", current.signature, exc)
                if exc.transient:
                    return  # RPC bermasalah: jangan bayar retry untuk setiap baris di bawah lock
                seen = Observation("absent")
            self._apply(current, seen)

    def _observe(self, row: SwapRow) -> Observation:
        slot = row.fill.slot if row.fill is not None else 0
        settled = row.settled_at or row.created_at
        recent = self._clock() - settled <= self._max_age
        return observe(self._rpc, row.signature or "", slot, margin_slots=self._margin,
                       judge_missing=recent)  # fmt: skip

    def _apply(self, row: SwapRow, seen: Observation) -> None:
        state = next_state(row.finality, row.finality_misses, seen)
        note = state.note if state.finality != row.finality else ""
        updated = self._store.mark_finality(row, state.finality, note, misses=state.misses)
        if updated.finality == "suspect" and row.finality != "suspect":
            self._alert(updated)
        elif updated.finality == "finalized" and row.finality == "suspect":
            _log.warning("%s: swap %s (%s) is finalized after all; suspect cleared", self._venue,
                         row.client_order_id, row.signature)  # fmt: skip

    def _alert(self, row: SwapRow) -> SwapRow:
        """Baris sudah ditandai suspect (tahan crash); peringatan dikirim lalu ditandai."""
        if row.finality_alerted:
            return row
        note = row.reason.rpartition("finality: ")[2] or "not finalized"
        text = (f"{self._venue}: swap {row.client_order_id} ({row.signature}) was recorded as"
                f" filled at confirmed but is suspect at finalized: {note}. The journal position"
                " was NOT changed; check the wallet and reconciliation, then `taos baseline` if"
                " the balance really differs")  # fmt: skip
        _log.error(text)
        if self._notify is not None:
            try:
                self._notify(text)
            except Exception:
                _log.exception("operator alert failed; retried on the next sync")
                return row
        return self._store.mark_alerted(row)


def _from_finalized(tx: Json, recorded_slot: int) -> Observation:
    meta, slot = tx.get("meta"), tx.get("slot")
    if not isinstance(meta, dict) or not isinstance(slot, int) or isinstance(slot, bool):
        raise malformed("finalized transaction without meta/slot")
    err = cast("Json", meta).get("err")
    if err is not None:
        return Observation("bad", f"finalized with error {json.dumps(err, sort_keys=True)}")
    if recorded_slot and slot != recorded_slot:
        return Observation("bad", f"finalized at slot {slot}, fill recorded at slot"
                                  f" {recorded_slot}")  # fmt: skip
    return Observation("finalized")
