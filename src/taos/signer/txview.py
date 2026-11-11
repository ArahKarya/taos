"""Dekode transaksi Solana tak bertanda tangan menjadi tampilan yang bisa diperiksa kebijakan.

Akun yang dimuat lewat address lookup table (ALT) baru diketahui setelah `alt.resolve_lookup_tables`
membaca tabelnya lewat RPC (`loaded_keys`). `static_account` tetap menolak indeks ALT untuk akun
yang wajib statis; `accounts` memberi daftar akun instruksi yang sudah di-resolve penuh dan menolak
bila ALT belum di-resolve.
"""

import base64
import binascii
import dataclasses
import hashlib
from dataclasses import dataclass

from solders.instruction import CompiledInstruction
from solders.message import Message, MessageV0, to_bytes_versioned
from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction

# Batas paket Solana: transaksi yang lebih besar tidak bisa dikirim ke jaringan.
MAX_TX_BYTES = 1232


class PolicyViolation(Exception):  # noqa: N818 - nama domain: pelanggaran kebijakan, bukan bug
    """Transaksi ditolak. Pesan aman dikirim ke klien dan dicatat (tanpa material kunci)."""


@dataclass(frozen=True)
class TxView:
    message: Message | MessageV0
    static_keys: tuple[Pubkey, ...]
    instructions: tuple[CompiledInstruction, ...]
    loaded_count: int
    message_hash: str
    signature_slots: int
    loaded_keys: tuple[Pubkey, ...] | None = None  # writable lalu readonly, urutan runtime v0

    @property
    def uses_lookup_tables(self) -> bool:
        return isinstance(self.message, MessageV0) and len(self.message.address_table_lookups) > 0

    @property
    def fee_payer(self) -> Pubkey:
        return self.static_keys[0]

    def program_id(self, ix: CompiledInstruction) -> Pubkey:
        # Program yang dipanggil wajib ada di kunci statis (aturan runtime Solana juga).
        if ix.program_id_index >= len(self.static_keys):
            raise PolicyViolation("program id is not a static account key")
        return self.static_keys[ix.program_id_index]

    def account_count(self, ix: CompiledInstruction) -> int:
        return len(bytes(ix.accounts))

    def static_account(self, ix: CompiledInstruction, position: int) -> Pubkey:
        """Alamat akun ke-`position` instruksi; ditolak bila dari ALT atau tidak ada."""
        index = self._index(ix, position)
        if index >= len(self.static_keys):
            raise PolicyViolation("a policy-checked account is loaded from a lookup table")
        return self.static_keys[index]

    def all_keys(self) -> tuple[Pubkey, ...]:
        """Kunci statis + kunci dari ALT; ditolak bila transaksi memakai ALT yang belum dibaca."""
        if self.loaded_keys is None:
            if self.loaded_count:
                raise PolicyViolation("address lookup tables were not resolved")
            return self.static_keys
        return self.static_keys + self.loaded_keys

    def accounts(self, ix: CompiledInstruction) -> tuple[Pubkey, ...]:
        """Semua akun instruksi, termasuk yang dimuat lewat ALT (sudah di-resolve)."""
        keys = self.all_keys()
        return tuple(keys[index] for index in bytes(ix.accounts))

    def account(self, ix: CompiledInstruction, position: int) -> Pubkey:
        """Alamat akun ke-`position`, statis atau dari ALT yang sudah di-resolve."""
        return self.all_keys()[self._index(ix, position)]

    def with_loaded_keys(self, loaded: tuple[Pubkey, ...]) -> "TxView":
        if len(loaded) != self.loaded_count:
            raise PolicyViolation("lookup table resolution returned the wrong number of accounts")
        if len(set(self.static_keys + loaded)) != len(self.static_keys) + len(loaded):
            raise PolicyViolation("transaction lists a duplicate account key (lookup table)")
        return dataclasses.replace(self, loaded_keys=loaded)

    def _index(self, ix: CompiledInstruction, position: int) -> int:
        accounts = bytes(ix.accounts)
        if position >= len(accounts):
            raise PolicyViolation("instruction has too few accounts")
        return accounts[position]


def decode_transaction(encoded: str) -> TxView:
    """base64 → transaksi + tampilan. Semua kegagalan dekode = PolicyViolation (tolak)."""
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise PolicyViolation("transaction is not valid base64") from None
    if not raw or len(raw) > MAX_TX_BYTES:
        raise PolicyViolation(f"transaction size must be 1..{MAX_TX_BYTES} bytes")
    try:
        tx = VersionedTransaction.from_bytes(raw)
    except (ValueError, TypeError):
        raise PolicyViolation("transaction could not be decoded") from None
    return _view(tx)


def _view(tx: VersionedTransaction) -> TxView:
    message = tx.message
    if not isinstance(message, (Message, MessageV0)):
        raise PolicyViolation("unsupported transaction message version")
    static_keys = tuple(message.account_keys)
    if not static_keys:
        raise PolicyViolation("transaction has no account keys")
    if len(set(static_keys)) != len(static_keys):
        raise PolicyViolation("transaction lists a duplicate account key")
    loaded = 0
    if isinstance(message, MessageV0):
        for lookup in message.address_table_lookups:
            loaded += len(bytes(lookup.writable_indexes)) + len(bytes(lookup.readonly_indexes))
    instructions = tuple(message.instructions)
    total = len(static_keys) + loaded
    for ix in instructions:
        if any(index >= total for index in bytes(ix.accounts)):
            raise PolicyViolation("instruction references a missing account")
    digest = hashlib.sha256(to_bytes_versioned(message)).hexdigest()
    return TxView(message, static_keys, instructions, loaded, digest, len(tx.signatures))
