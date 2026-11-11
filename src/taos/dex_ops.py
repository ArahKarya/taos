"""Operator: lihat dan selesaikan swap Solana yang macet (`taos dex`, review #130 M2).

Swap yang belum pasti memblokir semua swap baru (tidak ada swap ganda). Bila node tidak pernah
memberi kepastian, atau fill yang sudah mendarat tidak terbaca, operator menyelesaikannya:

- `--as failed`: hanya bila signature TIDAK ada on-chain dan blockhash-nya sudah tidak berlaku
  (tidak akan pernah mendarat; baris `expired`, tanpa fee), atau transaksi mendarat dengan error
  (baris `failed` + lamport fee dari meta; `taos run` berikutnya membukukannya sekali, B56).
- `--as confirmed`: hanya bila transaksi mendarat tanpa error; qty BASE dan harga diisi operator
  (dari penjelajah blok) karena saldo transaksi tidak terbaca otomatis.

Selalu: `taos run` profil harus berhenti (lock profil), status on-chain diperiksa ulang tepat
sebelum menulis, butuh `--yes`, dan alasan + hasil cek dicatat di baris swap (`reason`).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal, Protocol, cast

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.domain.onchain import NATIVE_SOL_MINT, from_units
from taos.journal import db
from taos.live_solana import is_solana, resolve_rpc_url
from taos.oms.journal import OmsJournal
from taos.oms.tx_fees import TxFeeWaiverError, waive_tx_fee
from taos.runtime import ProfileBusyError, dex_tokens, profile_lock
from taos.signer.client import SignerClient
from taos.venues.base import VenueError
from taos.venues.solana_codec import SOL_DECIMALS, strict_int
from taos.venues.solana_rpc import Commitment, SignatureStatus, SolanaRpc
from taos.venues.solana_swaps import SwapFee, SwapFill, SwapRow, SwapStore
from taos.venues.solana_tx_fees import MAX_FEE_LAMPORTS
from taos.venues.solana_wallet import OwnerTokensRpc, outside_ata_warnings

Resolution = Literal["failed", "confirmed"]


class DexOpsError(ValueError):
    """Permintaan operator ditolak; tidak ada yang ditulis."""


class StatusRpc(Protocol):
    def signature_status(self, signature: str) -> SignatureStatus | None: ...

    def is_blockhash_valid(self, blockhash: str) -> bool: ...

    def get_transaction(
        self, signature: str, commitment: Commitment | None = None
    ) -> dict[str, object] | None: ...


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
        elif note.startswith("landed"):  # mendarat dengan error: fee jaringan terbakar
            lamports = _landed_lamports(client, row.signature)
            fee = None if lamports is None else _sol_fee(lamports, config, name)
            store.finish(row, "failed", reason=reason, fee=fee, fee_lamports=lamports)
        else:
            store.finish(row, "expired", reason=reason)
        return note
    finally:
        connection.close()


def _landed_lamports(rpc: StatusRpc, signature: str) -> int | None:
    """Lamport fee transaksi FAILED dari meta di commitment finalized (B56, review M3), dalam
    0..MAX_FEE_LAMPORTS (M1). Fee payer swap TAOS selalu wallet signer (kebijakan signer). Belum
    final / tak terbaca / tidak masuk akal = None: `taos run` membacanya ulang dan OMS
    membukukannya sekali; CLI tidak menilai fee (tanpa harga SOL di sini)."""
    try:
        tx = rpc.get_transaction(signature, "finalized")
        meta = tx.get("meta") if tx is not None else None
        if not isinstance(meta, dict):
            return None
        lamports = strict_int(cast("dict[str, object]", meta).get("fee"), "fee")
    except VenueError:
        return None
    return lamports if 0 <= lamports <= MAX_FEE_LAMPORTS else None


def _sol_fee(lamports: int, config: TaosConfig, name: str) -> SwapFee:
    sol = next((s for s, t in dex_tokens(config.venues[name]).items()
                if t.mint == NATIVE_SOL_MINT), "SOL")  # fmt: skip
    return SwapFee(from_units(lamports, SOL_DECIMALS), sol)


def unbooked_fee_lines(profile: str) -> tuple[str, ...]:
    """Untuk `taos status`: fee swap FAILED per venue Solana yang BELUM dibukukan OMS (B56):
    tertunda (tanpa harga/meta), belum disinkronkan, atau dari sebelum migrasi 0011."""
    paths = profile_paths(profile)
    config = load_config(paths.config)
    names = [n for n, v in config.venues.items() if is_solana(v)]
    if not names:
        return ()
    connection = db.open_database(paths.trades_db, "trades")
    try:
        lines: list[str] = []
        for name in names:
            fees, unread = SwapStore(connection, name, clock=_utcnow).unbooked_failed_fees()
            if fees:
                total = ", ".join(f"{amount} {asset}" for asset, amount in sorted(fees.items()))
                lines.append(f"{name}: fees of failed swaps not booked in PnL: {total}")
            if unread:
                lines.append(f"{name}: {unread} failed swap fee(s) not read yet (not booked;"
                             " opening orders stay blocked until booked or `taos dex"
                             " waive-fee`)")  # fmt: skip
        return tuple(lines)
    finally:
        connection.close()


def waive_fee(profile: str, signature: str, *, reason: str, actor: str) -> str:
    """`taos dex waive-fee` (operator, CLI saja, B56 review H1c): fee swap FAILED yang TERTUNDA
    dan terlacak, yang meta-nya tidak akan pernah terbaca, dibukukan 0 lewat UPDATE bersyarat
    yang sama dengan pembukuan biasa + jejak audit. Idempoten. `taos run` harus berhenti."""
    paths = profile_paths(profile)
    name = _venue(load_config(paths.config))
    try:
        with profile_lock(paths):
            return _waive(paths, name, signature, reason=reason, actor=actor)
    except ProfileBusyError:
        raise DexOpsError("stop `taos run` for this profile first") from None


def _waive(paths: ProfilePaths, name: str, signature: str, *, reason: str, actor: str) -> str:
    connection = db.open_database(paths.trades_db, "trades")
    try:
        tracked = connection.execute(
            "SELECT 1 FROM solana_swaps WHERE venue = ? AND signature = ? AND status = 'failed'"
            " AND fee_tracked = 1", (name, signature),
        ).fetchone()  # fmt: skip
        if tracked is None:
            raise DexOpsError(f"{signature} is not a tracked failed swap of {name}")
        journal = OmsJournal(connection, clock=_utcnow)
        try:
            return waive_tx_fee(journal, name, signature, actor=actor, reason=reason,
                                now=_utcnow())  # fmt: skip
        except TxFeeWaiverError as exc:
            raise DexOpsError(str(exc)) from None
    finally:
        connection.close()


def token_account_check(
    profile: str, *, rpc: OwnerTokensRpc | None = None, wallet: str | None = None
) -> tuple[str, ...]:
    """Peringatan saldo token di luar ATA wallet (lihat `solana_wallet.outside_ata_warnings`).
    Wallet dari `taos signer` (harus berjalan); RPC dibuat sesudahnya."""
    paths = profile_paths(profile)
    config = load_config(paths.config)
    name = _venue(config)
    owner = wallet or SignerClient.for_profile(paths).pubkey()
    client = rpc or SolanaRpc(resolve_rpc_url(paths, config.venues[name]))
    return outside_ata_warnings(client, owner, dex_tokens(config.venues[name]))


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
