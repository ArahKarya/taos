"""Klien JSON-RPC Solana untuk venue DEX live (F7-3, #134). httpx biasa, tanpa solana-py.

Idempotensi (docs/specs/F7-dex-solana.md §F7-3): signature transaksi = id order venue dan sudah
diketahui sebelum dikirim (`signature_of`). `send_transaction` tidak pernah mencoba ulang sendiri
(`maxRetries=0`, satu request HTTP) dan melaporkan hasil sebagai salah satu dari:
signature (terkirim/sudah diproses), `SendRejectedError` (pasti tidak disiarkan panggilan ini),
atau `SendUncertainError` (mungkin terkirim). Setelah kirim, `await_confirmation` memutuskan:
CONFIRMED / FAILED / EXPIRED / UNKNOWN. Swap baru hanya boleh dibangun setelah FAILED, EXPIRED,
atau penolakan pasti; UNKNOWN berarti cek signature lagi, jangan kirim ulang swap baru.

JSON dibaca dengan `parse_float=Decimal` sehingga tidak ada nilai yang lewat float (aturan #3);
lamport dan jumlah token dibaca sebagai bilangan bulat. Klasifikasi error: `solana_codec`.
"""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from http import HTTPStatus
from typing import Literal, Protocol, cast

import httpx

from taos.venues.solana_codec import (
    SendRejectedError,
    SendUncertainError,
    SolanaRpcError,
    TokenAccount,
    classify_read_error,
    classify_send_error,
    malformed,
    raw_amount,
    signature_of,
    strict_int,
)

Commitment = Literal["processed", "confirmed", "finalized"]
Json = dict[str, object]

_log = logging.getLogger("taos.venues.solana")
_RANK: dict[str, int] = {"processed": 0, "confirmed": 1, "finalized": 2}
DEFAULT_ATTEMPTS = 3
DEFAULT_BACKOFF = timedelta(milliseconds=500)
MAX_BACKOFF = timedelta(seconds=5)
DEFAULT_POLL = timedelta(seconds=2)
REQUEST_TIMEOUT_SECONDS = 15
# Kedaluwarsa diukur pada block height finalized: kalau tinggi finalized sudah melewati
# lastValidBlockHeight dan signature belum terlihat, transaksi tidak akan pernah mendarat.
EXPIRY_COMMITMENT: Commitment = "finalized"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _sleep(delay: timedelta) -> None:
    time.sleep(delay.total_seconds())


@dataclass(frozen=True)
class Blockhash:
    blockhash: str
    last_valid_block_height: int


@dataclass(frozen=True)
class SignatureStatus:
    slot: int
    commitment: Commitment | None
    err: str | None  # JSON error transaksi (sort_keys), None bila sukses

    def reached(self, target: Commitment) -> bool:
        return self.commitment is not None and _RANK[self.commitment] >= _RANK[target]


class ConfirmationKind(StrEnum):
    CONFIRMED = "confirmed"
    FAILED = "failed"  # mendarat dengan error: fee terbayar, swap tidak terjadi
    EXPIRED = "expired"  # tidak mendarat dan tidak akan pernah: aman membangun swap baru
    UNKNOWN = "unknown"  # timeout: cek signature lagi, JANGAN kirim swap baru


@dataclass(frozen=True)
class Confirmation:
    kind: ConfirmationKind
    reason: str | None = None
    slot: int | None = None


class SolanaRpc:
    def __init__(  # noqa: PLR0913 - semua keyword-only selain url, injeksi test
        self,
        url: str,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[timedelta], None] = _sleep,
        commitment: Commitment = "confirmed",
        attempts: int = DEFAULT_ATTEMPTS,
        backoff: timedelta = DEFAULT_BACKOFF,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be >= 1")
        self._url = url
        self._client = client or httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS)
        self.clock = clock
        self.sleep = sleep
        self._commitment: Commitment = commitment
        self._attempts = attempts
        self._backoff = backoff

    # --- baca ------------------------------------------------------------------------------

    def latest_blockhash(self) -> Blockhash:
        value = self._value("getLatestBlockhash", [{"commitment": self._commitment}])
        body = _obj(value, "getLatestBlockhash")
        return Blockhash(
            blockhash=_str(body.get("blockhash"), "blockhash"),
            last_valid_block_height=strict_int(body.get("lastValidBlockHeight"),
                                               "lastValidBlockHeight"),
        )  # fmt: skip

    def block_height(self, commitment: Commitment | None = None) -> int:
        result = self._call("getBlockHeight", [{"commitment": commitment or self._commitment}])
        return strict_int(result, "block height")

    def balance(self, pubkey: str) -> int:
        """Saldo native dalam lamport."""
        value = self._value("getBalance", [pubkey, {"commitment": self._commitment}])
        return strict_int(value, "balance")

    def token_balances(self, owner: str, mint: str) -> tuple[TokenAccount, ...]:
        config = {"encoding": "jsonParsed", "commitment": self._commitment}
        params: list[object] = [owner, {"mint": mint}, config]
        value = self._value("getTokenAccountsByOwner", params)
        if not isinstance(value, list):
            raise malformed("getTokenAccountsByOwner value is not a list")
        return tuple(_token_account(item) for item in cast("list[object]", value))

    def signature_status(self, signature: str) -> SignatureStatus | None:
        params: list[object] = [[signature], {"searchTransactionHistory": True}]
        value = self._value("getSignatureStatuses", params)
        if not isinstance(value, list) or len(cast("list[object]", value)) != 1:
            raise malformed("getSignatureStatuses value must hold one entry")
        entry = cast("list[object]", value)[0]
        return None if entry is None else _status(entry)

    def get_transaction(self, signature: str) -> Json | None:
        """Transaksi jsonParsed (v0) atau None bila belum/tidak ditemukan."""
        config = {"encoding": "jsonParsed", "commitment": self._commitment,
                  "maxSupportedTransactionVersion": 0}  # fmt: skip
        result = self._call("getTransaction", [signature, config])
        if result is None:
            return None
        return _obj(result, "getTransaction")

    # --- kirim -----------------------------------------------------------------------------

    def send_transaction(self, signed_tx_b64: str) -> str:
        """Kirim sekali. Kembalikan signature; lihat docstring modul untuk arti error."""
        signature = signature_of(signed_tx_b64)  # ValueError bila belum ditandatangani
        config = {"encoding": "base64", "skipPreflight": False,
                  "preflightCommitment": self._commitment, "maxRetries": 0}  # fmt: skip
        try:
            body = self._post("sendTransaction", [signed_tx_b64, config])
        except SolanaRpcError as exc:
            raise SendUncertainError(str(exc), signature=signature, code=exc.code) from None
        if "error" in body:
            error = classify_send_error(body["error"], signature)
            if error is not None:
                raise error
            return signature  # sudah diproses: transaksi ini sudah mendarat
        if body.get("result") != signature:
            raise SendUncertainError(f"RPC returned signature {body.get('result')!r}",
                                     signature=signature)  # fmt: skip
        return signature

    # --- HTTP ------------------------------------------------------------------------------

    def _value(self, method: str, params: list[object]) -> object:
        result = _obj(self._call(method, params), method)
        if "value" not in result:
            raise malformed(f"{method} result has no value")
        return result["value"]

    def _call(self, method: str, params: list[object]) -> object:
        for attempt in range(1, self._attempts + 1):
            try:
                body = self._post(method, params)
                if "error" in body:
                    raise classify_read_error(body["error"], method)
                if "result" not in body:
                    raise malformed(f"{method} response has neither result nor error")
                return body["result"]
            except SolanaRpcError as error:
                if not error.transient or attempt == self._attempts:
                    raise
                self.sleep(min(MAX_BACKOFF, self._backoff * 2 ** (attempt - 1)))
        raise SolanaRpcError("unreachable", transient=False)  # pragma: no cover

    def _post(self, method: str, params: list[object]) -> Json:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        try:
            response = self._client.post(self._url, json=payload)
        except httpx.TransportError as exc:
            raise SolanaRpcError(f"{method} network error: {type(exc).__name__}",
                                 transient=True) from None  # fmt: skip
        status = response.status_code
        if status != HTTPStatus.OK:
            transient = status == HTTPStatus.TOO_MANY_REQUESTS or status >= 500
            raise SolanaRpcError(f"{method} HTTP {status}", transient=transient)
        try:
            body: object = json.loads(response.content, parse_float=Decimal)
        except ValueError:
            raise malformed(f"{method} body is not JSON") from None
        return _obj(body, method)


def _obj(value: object, what: str) -> Json:
    if not isinstance(value, dict):
        raise malformed(f"{what} is not an object")
    return cast("Json", value)


def _str(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise malformed(f"{what} must be a non-empty string")
    return value


def _status(entry: object) -> SignatureStatus:
    body = _obj(entry, "signature status")
    level = body.get("confirmationStatus")
    if level is not None and level not in _RANK:
        raise malformed(f"unknown confirmationStatus {level!r}")
    err = body.get("err")
    return SignatureStatus(
        slot=strict_int(body.get("slot"), "slot"),
        commitment=cast("Commitment | None", level),
        err=None if err is None else json.dumps(err, sort_keys=True, default=str),
    )


def _token_account(item: object) -> TokenAccount:
    try:
        entry = _obj(item, "token account")
        info = cast("Json", cast("Json", cast("Json", cast("Json", entry["account"])["data"])
                                 ["parsed"])["info"])  # fmt: skip
        amount = cast("Json", info["tokenAmount"])
        return TokenAccount(
            address=_str(entry["pubkey"], "pubkey"), mint=_str(info["mint"], "mint"),
            amount=raw_amount(amount["amount"], "tokenAmount"),
            decimals=strict_int(amount["decimals"], "decimals"),
        )  # fmt: skip
    except (KeyError, TypeError) as exc:
        raise malformed(f"token account: {type(exc).__name__} {exc}") from None


# --- konfirmasi ----------------------------------------------------------------------------


class ConfirmationRpc(Protocol):
    clock: Callable[[], datetime]
    sleep: Callable[[timedelta], None]

    def block_height(self, commitment: Commitment | None = None) -> int: ...

    def signature_status(self, signature: str) -> SignatureStatus | None: ...


def await_confirmation(  # noqa: PLR0913 - keyword-only selain rpc/signature/batas
    rpc: ConfirmationRpc,
    signature: str,
    last_valid_block_height: int,
    *,
    commitment: Commitment = "confirmed",
    timeout: timedelta,
    poll_interval: timedelta = DEFAULT_POLL,
) -> Confirmation:
    """Tunggu nasib `signature`. EXPIRED hanya bila tinggi blok finalized > lastValid dan
    signature tetap tidak terlihat; timeout = UNKNOWN (pemanggil cek ulang, tidak kirim ulang)."""
    deadline = rpc.clock() + timeout
    while True:
        try:
            outcome = _poll_once(rpc, signature, last_valid_block_height, commitment)
        except SolanaRpcError as error:
            if not error.transient:
                raise
            _log.warning("solana confirmation poll failed (transient): %s", error)
            outcome = None
        if outcome is not None:
            return outcome
        if rpc.clock() >= deadline:
            return Confirmation(ConfirmationKind.UNKNOWN)
        rpc.sleep(poll_interval)


def _poll_once(
    rpc: ConfirmationRpc, signature: str, last_valid: int, commitment: Commitment
) -> Confirmation | None:
    # Tinggi blok dibaca SEBELUM status: kalau status kosong sesudahnya, transaksi belum
    # mendarat di blok mana pun sampai tinggi itu, sehingga EXPIRED tidak salah karena balapan.
    height = rpc.block_height(EXPIRY_COMMITMENT)
    status = rpc.signature_status(signature)
    if status is None:
        return Confirmation(ConfirmationKind.EXPIRED) if height > last_valid else None
    if not status.reached(commitment):
        return None  # error pada `processed` bisa saja di fork; tunggu sampai target
    if status.err is not None:
        return Confirmation(ConfirmationKind.FAILED, reason=status.err, slot=status.slot)
    return Confirmation(ConfirmationKind.CONFIRMED, slot=status.slot)


__all__ = [
    "Blockhash",
    "Commitment",
    "Confirmation",
    "ConfirmationKind",
    "ConfirmationRpc",
    "SendRejectedError",
    "SendUncertainError",
    "SignatureStatus",
    "SolanaRpc",
    "SolanaRpcError",
    "await_confirmation",
]
