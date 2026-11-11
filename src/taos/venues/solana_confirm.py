"""Konfirmasi transaksi Solana (F7-3, #134): CONFIRMED / FAILED / EXPIRED / UNKNOWN.

EXPIRED adalah SATU-SATUNYA bukti bahwa transaksi tidak akan pernah mendarat, sehingga syaratnya
ketat (eksekusi ganda lebih mahal daripada menunggu):
1. Pada `ExpiryPolicy.polls` putaran berturut-turut (berjarak `poll_interval`), tinggi blok
   finalized > lastValidBlockHeight DAN status signature kosong. Tinggi dibaca sebelum status
   supaya transaksi yang mendarat di antara dua bacaan tidak terlewat.
2. Pada putaran terakhir tinggi finalized sudah minimal `margin_blocks` di atas lastValid, jadi
   node yang sedikit tertinggal tidak cukup untuk memicu EXPIRED.
3. Cek akhir: `getTransaction(signature, finalized)` kosong, dan bila `blockhash` diberikan,
   `isBlockhashValid` menyatakan blockhash sudah tidak valid.
Status yang ketinggalan (node belum me-replay) tetap tertangkap oleh cek akhir `getTransaction`.
Endpoint RPC harus konsisten (lihat `solana_rpc`).

CONFIRMED/FAILED hanya setelah status mencapai commitment target (error pada `processed` bisa
berada di fork). Error RPC transient → terus polling; error non-transient → UNKNOWN dengan
alasan (tidak pernah FAILED/EXPIRED). Timeout → UNKNOWN: cek signature lagi, jangan bangun swap
baru.

Tindak lanjut (#130, belum di sini): (a) siaran ulang byte identik secara terbatas di dalam loop
konfirmasi demi liveness (aman karena signature sama, tetapi butuh akses byte dan kebijakan
batas); (b) untuk ukuran besar, venue sebaiknya menunggu `finalized` sebelum membangun ulang.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol, cast

from taos.venues.solana_codec import SolanaRpcError, malformed
from taos.venues.solana_rpc import Commitment, SignatureStatus

Json = dict[str, object]

_log = logging.getLogger("taos.venues.solana")
DEFAULT_POLL = timedelta(seconds=2)
EXPIRY_COMMITMENT: Commitment = "finalized"


class ConfirmationKind(StrEnum):
    CONFIRMED = "confirmed"
    FAILED = "failed"  # mendarat dengan error: fee terbayar, swap tidak terjadi
    EXPIRED = "expired"  # tidak mendarat dan tidak akan pernah: aman membangun swap baru
    UNKNOWN = "unknown"  # belum pasti: cek signature lagi, JANGAN bangun swap baru


@dataclass(frozen=True)
class Confirmation:
    kind: ConfirmationKind
    reason: str | None = None
    slot: int | None = None


@dataclass(frozen=True)
class ExpiryPolicy:
    polls: int = 2  # putaran berturut-turut "status kosong & tinggi finalized > lastValid"
    margin_blocks: int = 32  # jarak minimal tinggi finalized di atas lastValid

    def __post_init__(self) -> None:
        if self.polls < 2 or self.margin_blocks < 1:
            raise ValueError("expiry needs >= 2 polls and margin_blocks >= 1")


class ConfirmationRpc(Protocol):
    clock: Callable[[], datetime]
    sleep: Callable[[timedelta], None]

    def block_height(self, commitment: Commitment | None = None) -> int: ...

    def signature_status(self, signature: str) -> SignatureStatus | None: ...

    def get_transaction(
        self, signature: str, commitment: Commitment | None = None
    ) -> Json | None: ...

    def is_blockhash_valid(self, blockhash: str) -> bool: ...


@dataclass(frozen=True)
class _Watch:
    signature: str
    last_valid: int
    commitment: Commitment
    blockhash: str | None
    expiry: ExpiryPolicy


def await_confirmation(  # noqa: PLR0913 - keyword-only selain rpc/signature/batas
    rpc: ConfirmationRpc,
    signature: str,
    last_valid_block_height: int,
    *,
    commitment: Commitment = "confirmed",
    timeout: timedelta,
    poll_interval: timedelta = DEFAULT_POLL,
    blockhash: str | None = None,
    expiry: ExpiryPolicy | None = None,
) -> Confirmation:
    """Tunggu nasib `signature`. `blockhash` (lihat `blockhash_of`) memperkuat cek EXPIRED."""
    watch = _Watch(signature, last_valid_block_height, commitment, blockhash,
                   expiry or ExpiryPolicy())  # fmt: skip
    deadline = rpc.clock() + timeout
    streak = 0
    while True:
        try:
            outcome, streak = _step(rpc, watch, streak)
        except SolanaRpcError as error:
            if not error.transient:
                return Confirmation(ConfirmationKind.UNKNOWN, reason=f"rpc error: {error}")
            _log.warning("solana confirmation poll failed (transient): %s", error)
            outcome, streak = None, 0  # pengamatan terputus: hitung ulang dari awal
        if outcome is not None:
            return outcome
        if rpc.clock() >= deadline:
            return Confirmation(ConfirmationKind.UNKNOWN, reason="timeout")
        rpc.sleep(poll_interval)


def _step(rpc: ConfirmationRpc, watch: _Watch, streak: int) -> tuple[Confirmation | None, int]:
    height = rpc.block_height(EXPIRY_COMMITMENT)  # sebelum status: lihat docstring modul
    status = rpc.signature_status(watch.signature)
    if status is not None:
        return _from_status(status, watch.commitment), 0
    if height <= watch.last_valid:
        return None, 0
    streak += 1
    if streak < watch.expiry.polls or height - watch.last_valid < watch.expiry.margin_blocks:
        return None, streak
    return _final_check(rpc, watch), 0


def _from_status(status: SignatureStatus, commitment: Commitment) -> Confirmation | None:
    if not status.reached(commitment):
        return None  # error pada `processed` bisa saja di fork; tunggu sampai target
    if status.err is not None:
        return Confirmation(ConfirmationKind.FAILED, reason=status.err, slot=status.slot)
    return Confirmation(ConfirmationKind.CONFIRMED, slot=status.slot)


def _final_check(rpc: ConfirmationRpc, watch: _Watch) -> Confirmation | None:
    tx = rpc.get_transaction(watch.signature, EXPIRY_COMMITMENT)
    if tx is not None:  # status tadi basi: transaksi sudah final
        return _from_transaction(tx)
    if watch.blockhash is not None and rpc.is_blockhash_valid(watch.blockhash):
        return None
    return Confirmation(ConfirmationKind.EXPIRED)


def _from_transaction(tx: Json) -> Confirmation:
    meta, slot = tx.get("meta"), tx.get("slot")
    if not isinstance(meta, dict) or not isinstance(slot, int):
        raise malformed("finalized transaction without meta/slot")
    err = cast("Json", meta).get("err")
    if err is not None:
        reason = json.dumps(err, sort_keys=True, default=str)
        return Confirmation(ConfirmationKind.FAILED, reason=reason, slot=slot)
    return Confirmation(ConfirmationKind.CONFIRMED, slot=slot)
