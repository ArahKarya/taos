"""Operator: lihat dan selesaikan swap Solana yang macet (`taos dex`, review #130 M2).

Swap yang belum pasti memblokir semua swap baru (tidak ada swap ganda). Bila node tidak pernah
memberi kepastian, atau fill yang sudah mendarat tidak terbaca, operator menyelesaikannya:

- `--as failed`: hanya bila signature TIDAK ada on-chain dan blockhash-nya sudah tidak berlaku
  (tidak akan pernah mendarat), atau transaksi mendarat dengan error. Baris menjadi `expired`.
- `--as confirmed`: hanya bila transaksi mendarat tanpa error; qty BASE dan harga diisi operator
  (dari penjelajah blok) karena saldo transaksi tidak terbaca otomatis.

Selalu: `taos run` profil harus berhenti (lock profil), status on-chain diperiksa ulang tepat
sebelum menulis, butuh `--yes`, dan alasan + hasil cek dicatat di baris swap (`reason`).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal, Protocol

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.live_solana import is_solana, resolve_rpc_url
from taos.runtime import ProfileBusyError, profile_lock
from taos.venues.solana_rpc import SignatureStatus, SolanaRpc
from taos.venues.solana_swaps import SwapFill, SwapRow, SwapStore

Resolution = Literal["failed", "confirmed"]


class DexOpsError(ValueError):
    """Permintaan operator ditolak; tidak ada yang ditulis."""


class StatusRpc(Protocol):
    def signature_status(self, signature: str) -> SignatureStatus | None: ...

    def is_blockhash_valid(self, blockhash: str) -> bool: ...


@dataclass(frozen=True)
class _Resolve:
    as_: Resolution
    signature: str | None
    filled_qty: Decimal | None
    price: Decimal | None
    fee: Decimal


def _venue(config: TaosConfig) -> str:
    for name, venue in config.venues.items():
        if is_solana(venue):
            return name
    raise DexOpsError("this profile has no live Solana venue (type: solana)")


def list_swaps(profile: str, *, limit: int = 50) -> tuple[SwapRow, ...]:
    paths = profile_paths(profile)
    name = _venue(load_config(paths.config))
    connection = db.open_database(paths.trades_db, "trades")
    try:
        return SwapStore(connection, name, clock=_utcnow).recent(limit)
    finally:
        connection.close()


def resolve_swap(  # noqa: PLR0913 - keyword-only, satu argumen per opsi CLI
    profile: str,
    client_order_id: str,
    *,
    as_: Resolution,
    yes: bool,
    signature: str | None = None,
    filled_qty: Decimal | None = None,
    price: Decimal | None = None,
    fee: Decimal = Decimal(0),
    rpc: StatusRpc | None = None,
) -> str:
    """Selesaikan satu swap pending; mengembalikan catatan hasil cek on-chain."""
    request = _Resolve(as_, signature, filled_qty, price, fee)
    _check_request(request, yes=yes)
    paths = profile_paths(profile)
    config = load_config(paths.config)
    name = _venue(config)
    try:
        with profile_lock(paths):
            return _resolve(paths, config, name=name, client_order_id=client_order_id,
                            request=request, rpc=rpc)  # fmt: skip
    except ProfileBusyError:
        raise DexOpsError("stop `taos run` for this profile first") from None


def _check_request(request: _Resolve, *, yes: bool) -> None:
    if not yes:
        raise DexOpsError("resolving a swap by hand needs --yes (the on-chain status is"
                          " re-checked first)")  # fmt: skip
    if request.as_ == "confirmed":
        qty, price = request.filled_qty, request.price
        if qty is None or price is None or qty <= 0 or price <= 0:
            raise DexOpsError("--as confirmed needs --filled-qty and --price (> 0) from the"
                              " block explorer")  # fmt: skip
        if request.fee < 0:
            raise DexOpsError("--fee cannot be negative")


def _resolve(  # noqa: PLR0913 - konteks profil + permintaan
    paths: ProfilePaths,
    config: TaosConfig,
    *,
    name: str,
    client_order_id: str,
    request: _Resolve,
    rpc: StatusRpc | None,
) -> str:
    connection = db.open_database(paths.trades_db, "trades")
    try:
        store = SwapStore(connection, name, clock=_utcnow)
        row = store.get(client_order_id)
        if row is None or row.status != "pending" or row.signature is None:
            raise DexOpsError(f"{client_order_id} is not a pending swap")
        if request.signature is not None and request.signature != row.signature:
            raise DexOpsError(f"signature does not match {client_order_id} ({row.signature})")
        client = rpc or SolanaRpc(resolve_rpc_url(paths, config.venues[name]))
        note = _recheck(client, row, request.as_)
        reason = f"operator resolve ({request.as_}): {note}"
        qty, price = request.filled_qty, request.price
        if request.as_ == "confirmed" and qty is not None and price is not None:
            quote = row.order.symbol.partition("/")[2]  # fee operator dalam token quote
            fill = SwapFill(qty, price, request.fee, quote, 0)
            store.finish(row, "confirmed", reason=reason, fill=fill)
        else:
            store.finish(row, "expired", reason=reason)
        return note
    finally:
        connection.close()


def _recheck(rpc: StatusRpc, row: SwapRow, as_: Resolution) -> str:
    assert row.signature is not None  # noqa: S101
    status = rpc.signature_status(row.signature)
    if status is None:
        if as_ == "confirmed":
            raise DexOpsError(f"{row.signature} is not found on-chain; cannot mark it confirmed")
        if row.blockhash is None or rpc.is_blockhash_valid(row.blockhash):
            raise DexOpsError(f"{row.signature} is not on-chain yet but can still land; wait"
                              " until its blockhash expires")  # fmt: skip
        return "not found on-chain and its blockhash expired"
    if status.err is None and as_ == "failed":
        raise DexOpsError(f"{row.signature} landed successfully; resolve it --as confirmed")
    if status.err is not None and as_ == "confirmed":
        raise DexOpsError(f"{row.signature} landed with an error; resolve it --as failed")
    return f"landed at slot {status.slot} ({status.commitment}), err={status.err}"


def _utcnow() -> datetime:
    return datetime.now(UTC)
