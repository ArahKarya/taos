"""Uji jalur signer -> kirim -> konfirmasi di devnet (F7-3, B45): transfer SOL ke diri sendiri.

Transaksi = satu instruksi System `Transfer` wallet -> wallet (tanpa ALT, tanpa compute budget),
jadi yang hilang hanya fee dasar 5000 lamport devnet. Kunci tetap di `taos signer`; modul ini
hanya membangun pesan tanpa tanda tangan, meminta tanda tangan dengan konteks `transfer_self`,
mengirim sekali, lalu menunggu konfirmasi (`await_confirmation`).

Hanya berjalan di devnet/testnet: genesis hash RPC diperiksa sebelum transaksi dibangun, jadi
mainnet ditolak sebelum signer diminta tanda tangan. Wallet devnet tanpa saldo ditolak node
("insufficient funds"); SOL devnet gratis dari faucet devnet (tanpa deposit apa pun).
"""

import base64
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Protocol

from solders.hash import Hash
from solders.message import Message
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

from taos.signer.client import SignerRejectedError, SignerUnavailableError
from taos.signer.protocol import SignContext
from taos.venues.solana_codec import (
    NATIVE_MINT,
    SendRejectedError,
    SendUncertainError,
    SolanaRpcError,
    blockhash_of,
    signature_of,
)
from taos.venues.solana_confirm import ConfirmationKind, ConfirmationRpc, await_confirmation
from taos.venues.solana_rpc import Blockhash

DEVNET_GENESIS = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"
TESTNET_GENESIS = "4uhcVJyU9pJkvQyS88uRDiswHXSCkY3zQawwpjk2NsNY"
MAINNET_GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
TEST_CLUSTERS = {DEVNET_GENESIS: "devnet", TESTNET_GENESIS: "testnet"}
DEFAULT_LAMPORTS = 1000
MAX_LAMPORTS = 1_000_000  # 0.001 SOL: cukup untuk membuktikan jalur, tidak lebih
DEFAULT_TIMEOUT = timedelta(seconds=90)


class SelftestRpc(ConfirmationRpc, Protocol):
    def genesis_hash(self) -> str: ...

    def latest_blockhash(self) -> Blockhash: ...

    def send_transaction(self, signed_tx_b64: str) -> str: ...


class TxSigner(Protocol):
    def pubkey(self) -> str: ...

    def sign(self, unsigned_tx_b64: str, context: SignContext) -> str: ...


class SelftestRefusedError(RuntimeError):
    """Selftest tidak dijalankan (mis. bukan devnet, jumlah di luar batas)."""


@dataclass(frozen=True)
class SelftestReport:
    cluster: str
    wallet: str
    lamports: int
    outcome: str  # confirmed | failed | expired | unknown | rejected | signer_rejected
    signature: str | None = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == ConfirmationKind.CONFIRMED.value


def build_transfer_self(wallet: str, lamports: int, blockhash: str) -> str:
    """Transaksi legacy tanpa tanda tangan: transfer `lamports` dari wallet ke wallet itu."""
    owner = Pubkey.from_string(wallet)
    instruction = transfer(TransferParams(from_pubkey=owner, to_pubkey=owner, lamports=lamports))
    message = Message.new_with_blockhash([instruction], owner, Hash.from_string(blockhash))
    unsigned = VersionedTransaction.populate(message, [Signature.default()])
    return base64.b64encode(bytes(unsigned)).decode()


def run_transfer_self(
    signer: TxSigner,
    rpc: SelftestRpc,
    *,
    lamports: int = DEFAULT_LAMPORTS,
    timeout: timedelta = DEFAULT_TIMEOUT,
) -> SelftestReport:
    if not 0 < lamports <= MAX_LAMPORTS:
        raise SelftestRefusedError(f"lamports must be 1..{MAX_LAMPORTS}")
    try:
        wallet = signer.pubkey()  # socket lokal dulu: tanpa signer tidak ada permintaan jaringan
    except SignerUnavailableError as exc:
        raise SelftestRefusedError(f"signer unavailable: {exc}") from None
    cluster = _test_cluster(rpc)
    recent = rpc.latest_blockhash()
    unsigned = build_transfer_self(wallet, lamports, recent.blockhash)
    context = SignContext("transfer_self", NATIVE_MINT, NATIVE_MINT, lamports, 0)
    report = SelftestReport(cluster, wallet, lamports, "signer_rejected")
    try:
        signed = signer.sign(unsigned, context)
    except SignerRejectedError as exc:
        return _with(report, "signer_rejected", None, exc.reason)
    except SignerUnavailableError as exc:
        raise SelftestRefusedError(f"signer unavailable: {exc}") from None
    return _send_and_confirm(rpc, report, signed, recent.last_valid_block_height, timeout)


def _send_and_confirm(
    rpc: SelftestRpc, report: SelftestReport, signed: str, last_valid: int, timeout: timedelta
) -> SelftestReport:
    signature = signature_of(signed)
    try:
        rpc.send_transaction(signed)
    except SendRejectedError as exc:
        hint = " (devnet SOL is free from the devnet faucet)" if exc.reason == (
            "insufficient_funds") else ""  # fmt: skip
        if exc.safe_to_rebuild or exc.reason == "insufficient_funds":
            return _with(report, "rejected", signature, f"{exc}{hint}")
    except SendUncertainError:
        pass  # mungkin terkirim: nasibnya diputuskan konfirmasi
    try:
        outcome = await_confirmation(rpc, signature, last_valid, timeout=timeout,
                                     blockhash=blockhash_of(signed))  # fmt: skip
    except SolanaRpcError as exc:
        return _with(report, "unknown", signature, str(exc))
    return _with(report, outcome.kind.value, signature, outcome.reason or "")


def _test_cluster(rpc: SelftestRpc) -> str:
    genesis = rpc.genesis_hash()
    cluster = TEST_CLUSTERS.get(genesis)
    if cluster is None:
        name = "mainnet" if genesis == MAINNET_GENESIS else f"unknown cluster {genesis}"
        raise SelftestRefusedError(f"the RPC endpoint is {name}; the selftest runs on devnet only")
    return cluster


def _with(
    report: SelftestReport, outcome: str, signature: str | None, detail: str
) -> SelftestReport:
    return replace(report, outcome=outcome, signature=signature, detail=detail)
