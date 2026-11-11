"""Protokol JSON-lines signer: satu permintaan per koneksi, satu baris jawaban.

Permintaan:
- `{"op": "pubkey"}` → `{"pubkey": "<base58>"}`
- `{"op": "sign", "tx": "<base64 VersionedTransaction>", "context": {...}}`
  → `{"signed_tx": "<base64>"}` atau `{"rejected": "<alasan>"}`

`context`: `purpose` ("swap" | "transfer_self"), `input_mint`, `output_mint` (base58),
`in_amount`, `min_out_amount` (bilangan bulat unit terkecil, sebagai string). Modul ini tidak
menyentuh kunci, jadi boleh diimpor proses agent/OMS.
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

ENCODING: Final = "utf-8"
# Transaksi Solana maks 1232 byte (~1.7 KB base64) + konteks: 8 KB sudah longgar.
MAX_REQUEST_BYTES: Final = 8 * 1024
MAX_REPLY_BYTES: Final = 8 * 1024
MAX_U64: Final = 2**64 - 1
Purpose = Literal["swap", "transfer_self"]
PURPOSES: Final = ("swap", "transfer_self")
_ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_UNSIGNED = re.compile(r"[0-9]{1,20}")


class RequestError(ValueError):
    """Permintaan tidak valid; dijawab sebagai `rejected`."""


@dataclass(frozen=True)
class SignContext:
    """Konteks yang dinyatakan klien. Signer memverifikasinya terhadap isi transaksi."""

    purpose: Purpose
    input_mint: str
    output_mint: str
    in_amount: int
    min_out_amount: int

    def to_json(self) -> dict[str, str]:
        return {
            "purpose": self.purpose,
            "input_mint": self.input_mint,
            "output_mint": self.output_mint,
            "in_amount": str(self.in_amount),
            "min_out_amount": str(self.min_out_amount),
        }


@dataclass(frozen=True)
class SignRequest:
    tx: str
    context: SignContext


def encode(message: dict[str, str]) -> bytes:
    return (json.dumps(message, separators=(",", ":")) + "\n").encode(ENCODING)


def parse_line(line: bytes) -> dict[str, Any]:
    try:
        body = json.loads(line.decode(ENCODING))
    except (ValueError, RecursionError):
        # ValueError mencakup JSONDecodeError/UnicodeDecodeError; RecursionError = JSON bersarang
        # terlalu dalam (review L4): tolak sebagai permintaan rusak, jangan biarkan thread mati.
        raise RequestError("request is not valid JSON") from None
    if not isinstance(body, dict):
        raise RequestError("request must be a JSON object")
    return cast("dict[str, Any]", body)


def parse_sign_request(body: dict[str, Any]) -> SignRequest:
    tx, context = body.get("tx"), body.get("context")
    if not isinstance(tx, str) or not tx:
        raise RequestError("tx must be a non-empty base64 string")
    if not isinstance(context, dict):
        raise RequestError("context must be an object")
    return SignRequest(tx=tx, context=parse_context(cast("dict[str, Any]", context)))


def parse_context(raw: dict[str, Any]) -> SignContext:
    purpose = raw.get("purpose")
    if purpose not in PURPOSES:
        raise RequestError(f"purpose must be one of {list(PURPOSES)}")
    return SignContext(
        purpose=purpose,
        input_mint=_address(raw.get("input_mint"), "input_mint"),
        output_mint=_address(raw.get("output_mint"), "output_mint"),
        in_amount=_units(raw.get("in_amount"), "in_amount"),
        min_out_amount=_units(raw.get("min_out_amount"), "min_out_amount"),
    )


def _address(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ADDRESS.fullmatch(value):
        raise RequestError(f"{field} must be a base58 address")
    return value


def _units(value: object, field: str) -> int:
    # String agar jumlah u64 tidak melewati float JSON di sisi mana pun (aturan #3).
    if not isinstance(value, str) or not _UNSIGNED.fullmatch(value):
        raise RequestError(f"{field} must be a string of digits (smallest units)")
    amount = int(value)
    if amount > MAX_U64:
        raise RequestError(f"{field} exceeds u64")
    return amount
