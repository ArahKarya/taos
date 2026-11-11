"""Codec Solana untuk venue DEX (F7-3, #134): angka eksak, signature, klasifikasi error RPC.

Jumlah on-chain adalah bilangan bulat unit terkecil. Kita hanya membaca `uiTokenAmount.amount`
(string bilangan bulat) dan `decimals`, lalu `Decimal(raw).scaleb(-decimals)` yang eksak.
`uiAmount` (float) dan `uiAmountString` tidak pernah dibaca (aturan #3).

Klasifikasi error kirim (`sendTransaction` dengan `skipPreflight=false`, `maxRetries=0`):
node mensimulasikan transaksi dulu dan tidak meneruskannya bila simulasi gagal, dan dengan
`maxRetries=0` node tidak menyiarkan ulang sendiri. Penolakan hanya membuktikan bahwa PANGGILAN
ITU tidak menyiarkan apa pun; salinan byte yang sama dari panggilan sebelumnya (mis. yang
berakhir `SendUncertainError`) bisa saja sudah atau masih akan mendarat. Karena itu
`SendRejectedError.safe_to_rebuild` hanya `True` bila error membuktikan byte INI tidak akan
pernah dieksekusi di mana pun (sifat deterministik byte, bukan keadaan bank). Selain itu,
satu-satunya jalan membangun swap baru adalah `await_confirmation(...)` yang memberi EXPIRED
(atau FAILED: transaksi mendarat dengan error, signature sudah terpakai).

- -32002 `BlockhashNotFound` → ditolak, `blockhash_not_found`, transient, TIDAK aman dibangun
  ulang: blockhash bisa basi karena salinan lama sudah lama beredar (dan mungkin mendarat), atau
  node tertinggal.
- -32002 `AlreadyProcessed` → bukan error: signature sudah ada di bank; lanjut konfirmasi.
- -32002 `InsufficientFundsForFee`/`InsufficientFundsForRent`/`AccountNotFound` (pembayar fee
  belum pernah didanai), atau log simulasi berisi "insufficient funds"/"insufficient lamports"
  → ditolak, `insufficient_funds`, tidak transient, tidak aman: tergantung keadaan saldo;
  salinan lama bisa mendarat saat keadaan berbeda.
- -32002 lainnya (mis. slippage Jupiter) → ditolak, `simulation_failed`, tidak transient, tidak
  aman (alasan sama: tergantung keadaan).
- -32003 → ditolak, `signature_invalid`, tidak transient, AMAN: tanda tangan byte ini tidak
  valid, tidak ada validator yang bisa mengeksekusinya.
- -32005 → ditolak, `node_unhealthy`, transient, tidak aman: node menolak sebelum simulasi.
- -32602 dengan pesan "sanitize" → ditolak, `invalid_request`, tidak transient, AMAN: pesan
  transaksi rusak ditolak semua validator. -32602 lain → `invalid_request`, tidak aman.
- Kode lain, HTTP 429/5xx, timeout, body bukan JSON, signature hasil berbeda → TIDAK PASTI
  (`SendUncertainError`, transient): mungkin terkirim; tunggu `await_confirmation`.
  HTTP 429 sengaja dianggap tidak pasti: biayanya hanya menunggu blockhash kedaluwarsa.

Error baca: HTTP 429/5xx/timeout, JSON-RPC 429, -32004, -32005, -32014 → transient; lainnya
(mis. -32602 parameter, -32015 versi transaksi) → tidak transient.
"""

import base64
import binascii
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from taos.venues.base import VenueError

NATIVE_MINT = "So11111111111111111111111111111111111111112"
SOL_DECIMALS = 9
_SIGNATURE_LEN = 64
_KEY_LEN = 32
_HEADER_LEN = 3
_VERSION_PREFIX = 0x80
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
# `AccountNotFound` di tingkat transaksi = akun pembayar fee belum pernah menerima dana ("found
# no record of a prior credit"); devnet mengembalikannya dengan logs kosong (#141).
_INSUFFICIENT_ERRS = frozenset(
    {"InsufficientFundsForFee", "InsufficientFundsForRent", "AccountNotFound"}
)
_INSUFFICIENT_LOGS = ("insufficient funds", "insufficient lamports")

Json = dict[str, object]


# --- error ---------------------------------------------------------------------------------


class SolanaRpcError(VenueError):
    """Kegagalan RPC Solana. `code` = kode JSON-RPC bila ada."""

    def __init__(self, message: str, *, transient: bool, code: int | None = None) -> None:
        super().__init__(message[:300], transient=transient)
        self.code = code


class SendRejectedError(SolanaRpcError):
    """Panggilan `sendTransaction` ini tidak menyiarkan `signature`. `reason` dan
    `safe_to_rebuild` lihat tabel modul; tanpa `safe_to_rebuild`, tunggu `await_confirmation`."""

    def __init__(  # noqa: PLR0913 - keyword-only selain reason/message
        self,
        reason: str,
        message: str,
        *,
        transient: bool,
        code: int | None,
        signature: str,
        safe_to_rebuild: bool,
    ) -> None:
        super().__init__(f"send rejected ({reason}): {message}", transient=transient, code=code)
        self.reason = reason
        self.signature = signature
        self.safe_to_rebuild = safe_to_rebuild


class SendUncertainError(SolanaRpcError):
    """Transaksi mungkin terkirim. Pemanggil wajib menunggu `signature` sampai CONFIRMED/FAILED
    atau EXPIRED; tidak boleh membangun swap baru sebelum itu."""

    def __init__(self, message: str, *, signature: str, code: int | None = None) -> None:
        super().__init__(f"send outcome unknown: {message}", transient=True, code=code)
        self.signature = signature
        self.safe_to_rebuild = False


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
        reason, transient = _preflight_reason(data)
        if reason is None:
            return None
        detail = f"{message}: {json.dumps(data.get('err'), sort_keys=True, default=str)}"
        return SendRejectedError(reason, detail, transient=transient, code=code,
                                 signature=signature, safe_to_rebuild=False)  # fmt: skip
    if code == SIGNATURE_FAILED:
        return SendRejectedError("signature_invalid", message, transient=False, code=code,
                                 signature=signature, safe_to_rebuild=True)  # fmt: skip
    if code == NODE_UNHEALTHY:
        return SendRejectedError("node_unhealthy", message, transient=True, code=code,
                                 signature=signature, safe_to_rebuild=False)  # fmt: skip
    if code == INVALID_PARAMS:
        sanitize = "sanitize" in message.lower()
        return SendRejectedError("invalid_request", message, transient=False, code=code,
                                 signature=signature, safe_to_rebuild=sanitize)  # fmt: skip
    return SendUncertainError(f"({code}) {message}", signature=signature, code=code)


def _preflight_reason(data: Json) -> tuple[str | None, bool]:
    err = data.get("err")
    name = err if isinstance(err, str) else next(iter(cast("Json", err)), "") if isinstance(
        err, dict) else ""  # fmt: skip
    if name == "AlreadyProcessed":
        return None, False
    if name == "BlockhashNotFound":
        return "blockhash_not_found", True
    logs = data.get("logs")
    lines = [str(line).lower() for line in cast("list[object]", logs)] if isinstance(
        logs, list) else []  # fmt: skip
    if name in _INSUFFICIENT_ERRS or any(m in line for line in lines for m in _INSUFFICIENT_LOGS):
        return "insufficient_funds", False
    return "simulation_failed", False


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


@dataclass(frozen=True)
class AccountState:
    """Satu entri `getMultipleAccounts` (jsonParsed). `token` hanya untuk akun token SPL
    (Token/Token-2022) yang ter-parse; `token_owner` = pemilik akun token itu."""

    address: str
    lamports: int
    program: str  # program pemilik akun (System, Token, Token-2022, ...)
    token: TokenAccount | None
    token_owner: str | None


# --- signature -----------------------------------------------------------------------------


def b58encode(data: bytes) -> str:
    number = int.from_bytes(data, "big")
    out = ""
    while number:
        number, rem = divmod(number, 58)
        out = _B58[rem] + out
    zeros = len(data) - len(data.lstrip(b"\x00"))
    return "1" * zeros + out


def _decode(signed_tx_b64: str) -> tuple[bytes, int]:
    """Byte transaksi dan offset awal pesan, sesudah memvalidasi tanda tangan pertama."""
    try:
        raw = base64.b64decode(signed_tx_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("transaction is not valid base64") from None
    count, offset = _compact_u16(raw, 0)
    if count < 1 or len(raw) < offset + count * _SIGNATURE_LEN:
        raise ValueError("transaction has no signature")
    if raw[offset : offset + _SIGNATURE_LEN] == bytes(_SIGNATURE_LEN):
        raise ValueError("transaction is not signed")
    return raw, offset


def signature_of(signed_tx_b64: str) -> str:
    """Signature pertama (fee payer) = id transaksi, dihitung sebelum dikirim (idempotensi)."""
    raw, offset = _decode(signed_tx_b64)
    return b58encode(raw[offset : offset + _SIGNATURE_LEN])


def blockhash_of(signed_tx_b64: str) -> str:
    """`recentBlockhash` pesan (legacy atau v0) untuk cek `isBlockhashValid`."""
    raw, offset = _decode(signed_tx_b64)
    count, _ = _compact_u16(raw, 0)
    start = offset + count * _SIGNATURE_LEN
    if start < len(raw) and raw[start] & _VERSION_PREFIX:
        start += 1  # pesan berversi: satu byte prefiks versi
    keys, keys_at = _compact_u16(raw, start + _HEADER_LEN)
    at = keys_at + keys * _KEY_LEN
    if len(raw) < at + _KEY_LEN:
        raise ValueError("truncated transaction message")
    return b58encode(raw[at : at + _KEY_LEN])


def _compact_u16(raw: bytes, start: int) -> tuple[int, int]:
    value = 0
    for index in range(3):
        if start + index >= len(raw):
            raise ValueError("truncated transaction")
        byte = raw[start + index]
        value |= (byte & 0x7F) << (7 * index)
        if not byte & 0x80:
            return value, start + index + 1
    raise ValueError("invalid compact-u16")
