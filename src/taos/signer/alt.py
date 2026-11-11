"""Resolusi address lookup table (ALT) di dalam signer (review #133 MEDIUM-1).

Akun yang dimuat lewat ALT tidak terlihat offline, jadi agent yang dikompromikan bisa
menyembunyikan akun token lain milik wallet di sana. Signer membaca sendiri setiap tabel lewat
RPC Solana dari config-nya (`signer.rpc_url`), lalu kebijakan diperiksa atas daftar akun penuh.

Tata letak akun ALT (program `AddressLookupTab1e1111111111111111111111111`): header 56 byte =
u32 tipe (1 = tabel) + u64 slot deaktivasi (u64::MAX = aktif) + u64 slot extend terakhir + u8
indeks awal extend + Option<Pubkey> authority (1 + 32 byte) + 2 byte padding; lalu alamat 32 byte.

Isi ALT hanya bisa ditambah (append-only) selama tabel aktif, dan tabel yang ditutup tidak bisa
dibuat ulang di alamat yang sama, jadi indeks yang sudah dibaca tetap menunjuk alamat yang sama
sampai blockhash transaksi kedaluwarsa. Indeks di luar isi tabel saat dibaca = tolak (mencegah
"extend setelah tanda tangan"). Semua kegagalan (jaringan, isi, pemilik, deaktivasi) = tolak.
"""

import base64
import binascii
import struct
import time
from collections.abc import Sequence
from typing import Final, Protocol, cast

import httpx
from solders.message import MessageV0
from solders.pubkey import Pubkey

from taos.signer import programs as p
from taos.signer.httpbound import BoundedHttpError, fetch_json
from taos.signer.txview import PolicyViolation, TxView

META_SIZE: Final = 56
ACTIVE_SLOT: Final = 2**64 - 1
MAX_ADDRESSES: Final = 256
# Jupiter memakai 1-4 tabel; batas ini membatasi jumlah panggilan RPC per permintaan.
MAX_LOOKUP_TABLES: Final = 8
# 256 alamat x 32 byte + header, dalam base64 + amplop JSON-RPC: ~12 KB.
MAX_RPC_BYTES: Final = 64 * 1024
_LOOKUP_TABLE_TYPE: Final = 1


class LookupTableError(Exception):
    """Tabel tidak bisa dibaca atau tidak sah; pesannya aman dikirim ke klien."""


class LookupTables(Protocol):
    def fetch(self, tables: Sequence[Pubkey]) -> dict[Pubkey, tuple[Pubkey, ...]]: ...


def parse_table(owner: str, data: bytes) -> tuple[Pubkey, ...]:
    """Isi akun ALT → daftar alamat. Pemilik, tipe, status aktif, dan ukuran diperiksa."""
    if owner != str(p.ADDRESS_LOOKUP_TABLE):
        raise LookupTableError("lookup table is not owned by the address lookup table program")
    if len(data) < META_SIZE or (len(data) - META_SIZE) % 32:
        raise LookupTableError("lookup table account data is malformed")
    kind, deactivation = struct.unpack_from("<IQ", data)
    if kind != _LOOKUP_TABLE_TYPE or data[21] not in (0, 1):
        raise LookupTableError("lookup table account data is malformed")
    if deactivation != ACTIVE_SLOT:
        raise LookupTableError("lookup table is deactivated")
    count = (len(data) - META_SIZE) // 32
    if count > MAX_ADDRESSES:
        raise LookupTableError("lookup table account data is malformed")
    offsets = range(META_SIZE, len(data), 32)
    return tuple(Pubkey.from_bytes(data[offset : offset + 32]) for offset in offsets)


class RpcLookupTables:
    """`getAccountInfo` (base64, commitment finalized) ke RPC milik signer, tenggat total."""

    def __init__(
        self,
        url: str,
        *,
        timeout_s: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = url
        self._timeout_s = timeout_s
        self._client = httpx.Client(timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._client.close()

    def fetch(self, tables: Sequence[Pubkey]) -> dict[Pubkey, tuple[Pubkey, ...]]:
        deadline = time.monotonic() + self._timeout_s
        found: dict[Pubkey, tuple[Pubkey, ...]] = {}
        for table in tables:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LookupTableError("lookup table unavailable: deadline exceeded")
            found[table] = self._fetch_one(table, remaining)
        return found

    def _fetch_one(self, table: Pubkey, timeout_s: float) -> tuple[Pubkey, ...]:
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [str(table), {"encoding": "base64", "commitment": "finalized"}],
        }
        try:
            reply = fetch_json(
                self._client,
                "POST",
                self._url,
                timeout_s=timeout_s,
                max_bytes=MAX_RPC_BYTES,
                body=request,
            )
        except BoundedHttpError as exc:
            raise LookupTableError(f"lookup table unavailable: {exc}") from None
        owner, data = _account(reply)
        return parse_table(owner, data)


def _account(reply: object) -> tuple[str, bytes]:
    """Jawaban JSON-RPC → (pemilik, data). Bentuk lain = tolak."""
    result = _field(reply, "result")
    value = _field(result, "value")
    if value is None:
        raise LookupTableError("lookup table account not found")
    owner, encoded = _field(value, "owner"), _field(value, "data")
    if not isinstance(owner, str) or not isinstance(encoded, list):
        raise LookupTableError("lookup table unavailable: unreadable RPC reply")
    parts = cast("list[object]", encoded)
    if len(parts) != 2 or parts[1] != "base64" or not isinstance(parts[0], str):
        raise LookupTableError("lookup table unavailable: unreadable RPC reply")
    try:
        return owner, base64.b64decode(parts[0], validate=True)
    except (binascii.Error, ValueError):
        raise LookupTableError("lookup table unavailable: unreadable RPC reply") from None


def _field(body: object, name: str) -> object:
    if not isinstance(body, dict):
        raise LookupTableError("lookup table unavailable: unreadable RPC reply")
    mapping = cast("dict[str, object]", body)
    if name not in mapping:
        raise LookupTableError("lookup table unavailable: unreadable RPC reply")
    return mapping[name]


def resolve_lookup_tables(view: TxView, tables: LookupTables) -> TxView:
    """Tampilan dengan `loaded_keys` terisi (writable semua tabel, lalu readonly semua tabel)."""
    message = view.message
    if not isinstance(message, MessageV0) or not message.address_table_lookups:
        return view
    lookups = list(message.address_table_lookups)
    if len(lookups) > MAX_LOOKUP_TABLES:
        raise PolicyViolation(f"transaction uses more than {MAX_LOOKUP_TABLES} lookup tables")
    try:
        contents = tables.fetch(list(dict.fromkeys(lookup.account_key for lookup in lookups)))
    except LookupTableError as exc:
        raise PolicyViolation(str(exc)) from None
    writable: list[Pubkey] = []
    readonly: list[Pubkey] = []
    for lookup in lookups:
        addresses = contents.get(lookup.account_key)
        if addresses is None:
            raise PolicyViolation("lookup table account not found")
        writable += [_pick(addresses, i) for i in bytes(lookup.writable_indexes)]
        readonly += [_pick(addresses, i) for i in bytes(lookup.readonly_indexes)]
    return view.with_loaded_keys((*writable, *readonly))


def _pick(addresses: tuple[Pubkey, ...], index: int) -> Pubkey:
    if index >= len(addresses):
        raise PolicyViolation("lookup table index is out of range")
    return addresses[index]
