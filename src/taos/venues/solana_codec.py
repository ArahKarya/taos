"""Codec Solana untuk venue DEX (F7-3, #134): jumlah eksak, signature, klasifikasi error RPC.

Jumlah on-chain adalah bilangan bulat unit terkecil. Kita hanya membaca `uiTokenAmount.amount`
(string bilangan bulat) dan `decimals`, lalu `Decimal(raw).scaleb(-decimals)` yang eksak.
`uiAmount` (float) dan `uiAmountString` tidak pernah dibaca (aturan #3).

Klasifikasi error kirim (`sendTransaction` dengan `skipPreflight=false`, `maxRetries=0`):
node mensimulasikan transaksi dulu dan tidak meneruskannya bila simulasi gagal, dan dengan
`maxRetries=0` node tidak menyiarkan ulang sendiri. Jadi "pasti tidak terkirim" berlaku per
panggilan: panggilan itu tidak menyiarkan apa pun. Panggilan lama dengan byte yang sama tetap
harus diselesaikan (konfirmasi atau kedaluwarsa) sebelum membangun swap baru.

- -32002 `BlockhashNotFound` → ditolak, `blockhash_not_found`, transient: blockhash basi atau
  terlalu baru bagi node; bangun ulang transaksi.
- -32002 `AlreadyProcessed` → bukan error: signature sudah ada di bank; lanjut konfirmasi.
- -32002 `InsufficientFundsForFee`/`InsufficientFundsForRent`, atau log simulasi berisi
  "insufficient funds"/"insufficient lamports" → ditolak, `insufficient_funds`, tidak transient.
- -32002 lainnya (mis. slippage Jupiter) → ditolak, `simulation_failed`, tidak transient.
- -32003 → ditolak, `signature_invalid`, tidak transient.
- -32005 → ditolak, `node_unhealthy`, transient: node menolak sebelum simulasi.
- -32602 → ditolak, `invalid_request`, tidak transient: transaksi/parameter rusak.
- Kode lain, HTTP 429/5xx, timeout, body bukan JSON, signature hasil berbeda → TIDAK PASTI
  (`SendUncertainError`, transient): mungkin terkirim; cek signature, jangan bangun swap baru.
  HTTP 429 sengaja dianggap tidak pasti: biayanya hanya menunggu blockhash kedaluwarsa.

Error baca: HTTP 429/5xx/timeout, JSON-RPC 429, -32004, -32005, -32014 → transient; lainnya
(mis. -32602 parameter, -32015 versi transaksi) → tidak transient.
"""

import base64
import binascii
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from taos.venues.base import VenueError

NATIVE_MINT = "So11111111111111111111111111111111111111112"
SOL_DECIMALS = 9
_SIGNATURE_LEN = 64
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

PREFLIGHT_FAILED = -32002
SIGNATURE_FAILED = -32003
BLOCK_NOT_AVAILABLE = -32004
NODE_UNHEALTHY = -32005
BLOCK_STATUS_NOT_AVAILABLE = -32014
INVALID_PARAMS = -32602
RATE_LIMITED = 429
_TRANSIENT_READ_CODES = frozenset(
    {RATE_LIMITED, BLOCK_NOT_AVAILABLE, NODE_UNHEALTHY, BLOCK_STATUS_NOT_AVAILABLE}
)
_INSUFFICIENT_ERRS = frozenset({"InsufficientFundsForFee", "InsufficientFundsForRent"})
_INSUFFICIENT_LOGS = ("insufficient funds", "insufficient lamports")

Json = dict[str, object]


# --- error ---------------------------------------------------------------------------------


class SolanaRpcError(VenueError):
    """Kegagalan RPC Solana. `code` = kode JSON-RPC bila ada."""

    def __init__(self, message: str, *, transient: bool, code: int | None = None) -> None:
        super().__init__(message[:300], transient=transient)
        self.code = code


class SendRejectedError(SolanaRpcError):
    """`sendTransaction` pasti tidak menyiarkan transaksi ini. `reason` lihat tabel modul."""

    def __init__(self, reason: str, message: str, *, transient: bool, code: int | None) -> None:
        super().__init__(f"send rejected ({reason}): {message}", transient=transient, code=code)
        self.reason = reason


class SendUncertainError(SolanaRpcError):
    """Transaksi mungkin terkirim. Pemanggil wajib menunggu `signature` sampai CONFIRMED/FAILED
    atau EXPIRED; tidak boleh membangun swap baru sebelum itu."""

    def __init__(self, message: str, *, signature: str, code: int | None = None) -> None:
        super().__init__(f"send outcome unknown: {message}", transient=True, code=code)
        self.signature = signature


def _error_parts(error: object) -> tuple[int | None, str, Json]:
    if not isinstance(error, dict):
        return None, repr(error), {}
    body = cast("Json", error)
    code = body.get("code")
    data = body.get("data")
    return (
        code if isinstance(code, int) else None,
        str(body.get("message", "")),
        cast("Json", data) if isinstance(data, dict) else {},
    )


def classify_read_error(error: object, method: str) -> SolanaRpcError:
    code, message, _data = _error_parts(error)
    transient = code in _TRANSIENT_READ_CODES
    return SolanaRpcError(f"{method} failed ({code}): {message}", transient=transient, code=code)


def classify_send_error(error: object, signature: str) -> SolanaRpcError | None:
    """Petakan error `sendTransaction`. `None` = sudah diproses (transaksi sudah mendarat)."""
    code, message, data = _error_parts(error)
    if code == PREFLIGHT_FAILED:
        return _classify_preflight(message, data, code)
    simple = {
        SIGNATURE_FAILED: ("signature_invalid", False),
        NODE_UNHEALTHY: ("node_unhealthy", True),
        INVALID_PARAMS: ("invalid_request", False),
    }
    if code in simple:
        reason, transient = simple[code]
        return SendRejectedError(reason, message, transient=transient, code=code)
    return SendUncertainError(f"({code}) {message}", signature=signature, code=code)


def _classify_preflight(message: str, data: Json, code: int) -> SendRejectedError | None:
    err = data.get("err")
    name = err if isinstance(err, str) else next(iter(cast("Json", err)), "") if isinstance(
        err, dict) else ""  # fmt: skip
    if name == "AlreadyProcessed":
        return None
    if name == "BlockhashNotFound":
        return SendRejectedError("blockhash_not_found", message, transient=True, code=code)
    logs = data.get("logs")
    lines = [str(line).lower() for line in cast("list[object]", logs)] if isinstance(
        logs, list) else []  # fmt: skip
    if name in _INSUFFICIENT_ERRS or any(m in line for line in lines for m in _INSUFFICIENT_LOGS):
        return SendRejectedError("insufficient_funds", message, transient=False, code=code)
    detail = f"{message}: {json.dumps(err, sort_keys=True, default=str)}"
    return SendRejectedError("simulation_failed", detail, transient=False, code=code)


def malformed(what: str) -> SolanaRpcError:
    return SolanaRpcError(f"malformed Solana response: {what}", transient=False)


# --- angka ---------------------------------------------------------------------------------


def to_decimal(raw: int, decimals: int) -> Decimal:
    """Unit terkecil → jumlah token, eksak (tanpa konteks pembulatan)."""
    return Decimal(raw).scaleb(-decimals)


def raw_amount(value: object, what: str) -> int:
    """String bilangan bulat non-negatif dari RPC → int. Selain itu (termasuk float) ditolak."""
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise malformed(f"{what} amount must be an integer string, got {value!r}")
    return int(value)


def strict_int(value: object, what: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise malformed(f"{what} must be an integer, got {value!r}")
    return value


@dataclass(frozen=True)
class TokenAccount:
    address: str
    mint: str
    amount: int  # unit terkecil
    decimals: int

    @property
    def value(self) -> Decimal:
        return to_decimal(self.amount, self.decimals)


# --- signature -----------------------------------------------------------------------------


def b58encode(data: bytes) -> str:
    number = int.from_bytes(data, "big")
    out = ""
    while number:
        number, rem = divmod(number, 58)
        out = _B58[rem] + out
    zeros = len(data) - len(data.lstrip(b"\x00"))
    return "1" * zeros + out


def signature_of(signed_tx_b64: str) -> str:
    """Signature pertama (fee payer) = id transaksi, dihitung sebelum dikirim (idempotensi)."""
    try:
        raw = base64.b64decode(signed_tx_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("transaction is not valid base64") from None
    count, offset = _compact_u16(raw)
    if count < 1 or len(raw) < offset + _SIGNATURE_LEN:
        raise ValueError("transaction has no signature")
    signature = raw[offset : offset + _SIGNATURE_LEN]
    if signature == bytes(_SIGNATURE_LEN):
        raise ValueError("transaction is not signed")
    return b58encode(signature)


def _compact_u16(raw: bytes) -> tuple[int, int]:
    value = 0
    for index in range(3):
        if index >= len(raw):
            raise ValueError("truncated transaction")
        byte = raw[index]
        value |= (byte & 0x7F) << (7 * index)
        if not byte & 0x80:
            return value, index + 1
    raise ValueError("invalid compact-u16")


# --- perubahan saldo dari transaksi --------------------------------------------------------


@dataclass(frozen=True)
class SwapAmounts:
    signature: str
    slot: int
    input_spent: Decimal
    output_received: Decimal
    fee_lamports: int

    @property
    def fee_sol(self) -> Decimal:
        return to_decimal(self.fee_lamports, SOL_DECIMALS)


@dataclass(frozen=True)
class TxBalanceChanges:
    """Perubahan saldo owner per mint (bertanda, eksak), di luar fee jaringan dan sewa akun.

    `deltas[NATIVE_MINT]` = SOL native + WSOL: perubahan lamport akun owner (fee dikembalikan
    bila owner fee payer) ditambah perubahan lamport akun token milik owner. Sewa akun token yang
    dibuat/ditutup tetap milik owner sehingga saling meniadakan; `rent_lamports` mencatat sewa
    yang kini terkunci (positif) atau dilepas (negatif) sebagai informasi.
    """

    signature: str
    slot: int
    owner: str
    fee_lamports: int
    fee_payer_is_owner: bool
    err: str | None
    deltas: Mapping[str, Decimal]
    rent_lamports: int

    def swap(self, input_mint: str, output_mint: str) -> SwapAmounts:
        if self.err is not None:
            raise ValueError(f"transaction {self.signature} failed: {self.err}")
        spent, received = -self.deltas[input_mint], self.deltas[output_mint]
        if spent <= 0 or received <= 0:
            raise ValueError(f"transaction {self.signature} is not a swap {input_mint}->"
                             f"{output_mint} for {self.owner}")  # fmt: skip
        return SwapAmounts(self.signature, self.slot, spent, received, self.fee_lamports)


@dataclass(frozen=True)
class _TokenRow:
    index: int
    mint: str
    amount: int
    decimals: int


def fills_from_transaction(tx: object, owner: str, mints: Iterable[str]) -> TxBalanceChanges:
    """Jumlah yang benar-benar dieksekusi untuk `owner` dari `getTransaction` (jsonParsed)."""
    try:
        return _changes(cast("Json", tx), owner, tuple(mints))
    except SolanaRpcError:
        raise
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
        raise malformed(f"transaction: {type(exc).__name__} {exc}") from None


def _changes(tx: Json, owner: str, mints: tuple[str, ...]) -> TxBalanceChanges:
    meta_value = tx["meta"]
    if not isinstance(meta_value, dict):
        raise malformed("transaction meta missing")
    meta = cast("Json", meta_value)
    keys = _account_keys(tx)
    pre = _lamports(meta, "preBalances", len(keys))
    post = _lamports(meta, "postBalances", len(keys))
    fee = strict_int(meta["fee"], "fee")
    payer = keys[0] == owner
    pre_tok, post_tok = _token_rows(meta, "preTokenBalances", owner), _token_rows(
        meta, "postTokenBalances", owner)  # fmt: skip
    deltas: dict[str, Decimal] = {}
    for mint in mints:
        if mint == NATIVE_MINT:
            deltas[mint] = to_decimal(_sol_delta(keys.index(owner), pre, post, pre_tok, post_tok)
                                      + (fee if payer else 0), SOL_DECIMALS)  # fmt: skip
        else:
            deltas[mint] = _token_delta(mint, pre_tok, post_tok)
    err = meta.get("err")
    return TxBalanceChanges(
        signature=str(cast("list[object]", cast("Json", tx["transaction"])["signatures"])[0]),
        slot=strict_int(tx["slot"], "slot"), owner=owner, fee_lamports=fee,
        fee_payer_is_owner=payer, err=None if err is None else json.dumps(err, sort_keys=True),
        deltas=deltas, rent_lamports=_rent(pre, post, pre_tok, post_tok),
    )  # fmt: skip


def _account_keys(tx: Json) -> list[str]:
    message = cast("Json", cast("Json", tx["transaction"])["message"])
    keys = cast("list[object]", message["accountKeys"])
    return [str(cast("Json", k)["pubkey"]) if isinstance(k, dict) else str(k) for k in keys]


def _lamports(meta: Json, name: str, count: int) -> list[int]:
    values = [strict_int(v, name) for v in cast("list[object]", meta[name])]
    if len(values) != count:
        raise malformed(f"{name} has {len(values)} entries for {count} accounts")
    return values


def _token_rows(meta: Json, name: str, owner: str) -> dict[int, _TokenRow]:
    rows: dict[int, _TokenRow] = {}
    for entry in cast("list[Json]", meta.get(name) or []):
        if entry.get("owner") != owner:
            continue
        ui = cast("Json", entry["uiTokenAmount"])
        index = strict_int(entry["accountIndex"], "accountIndex")
        rows[index] = _TokenRow(index, str(entry["mint"]), raw_amount(ui["amount"], name),
                                strict_int(ui["decimals"], "decimals"))  # fmt: skip
    return rows


def _token_delta(mint: str, pre: dict[int, _TokenRow], post: dict[int, _TokenRow]) -> Decimal:
    rows = [r for r in (*pre.values(), *post.values()) if r.mint == mint]
    if not rows:
        return Decimal(0)
    raw = sum(r.amount for r in post.values() if r.mint == mint) - sum(
        r.amount for r in pre.values() if r.mint == mint)  # fmt: skip
    return to_decimal(raw, rows[0].decimals)


def _sol_delta(
    owner_index: int,
    pre: list[int],
    post: list[int],
    pre_tok: dict[int, _TokenRow],
    post_tok: dict[int, _TokenRow],
) -> int:
    # Akun token milik owner (WSOL berisi sewa + jumlah) tetap harta owner: hitung lamport-nya.
    accounts = set(pre_tok) | set(post_tok)
    return post[owner_index] - pre[owner_index] + sum(post[i] - pre[i] for i in accounts)


def _rent(
    pre: list[int], post: list[int], pre_tok: dict[int, _TokenRow], post_tok: dict[int, _TokenRow]
) -> int:
    total = 0
    for index in set(pre_tok) | set(post_tok):
        lamports = post[index] - pre[index]
        before, after = pre_tok.get(index), post_tok.get(index)
        mint = after.mint if after is not None else pre_tok[index].mint
        if mint == NATIVE_MINT:  # lamport WSOL = sewa + jumlah token
            lamports -= (after.amount if after else 0) - (before.amount if before else 0)
        total += lamports
    return total
