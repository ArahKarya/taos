"""Tiruan signer, builder Jupiter `/swap`, dan RPC Solana untuk venue Solana live (#130).

Rantai palsu menyimpan saldo wallet (lamport + unit USDC) dan menerapkan delta swap saat
transaksi "mendarat", sehingga fill dari saldo transaksi dan rekonsiliasi bisa diuji tanpa
jaringan. Tidak ada kunci di sini: "tanda tangan" adalah byte unik per transaksi.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from taos.config import signer_schema
from taos.signer.client import SignerRejectedError, SignerUnavailableError
from taos.signer.protocol import SignContext
from taos.venues.solana_codec import (
    NATIVE_MINT,
    AccountState,
    SendRejectedError,
    SendUncertainError,
    TokenAccount,
    b58encode,
    signature_of,
)
from taos.venues.solana_jupiter import BuiltSwap
from taos.venues.solana_rpc import Commitment, SignatureStatus
from taos.venues.solana_wallet import ata_address
from tests.unit.venues.solana_fixtures import signed_tx_b64, token_balance

T0 = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
WALLET = "BS5QyQcsFbrep8mNrCh5DtnTaihB2C2HUZEW8UJbY2xM"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDC_ATA = "OwnerUsdcAta11111111111111111111111111111111"
JUP_MINT = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
JUP_ATA = "OwnerJupAta111111111111111111111111111111111"
LAST_VALID = 1000
TX_FEE = 5000 + 20_000
SYSTEM_PROGRAM = "11111111111111111111111111111111"

Json = dict[str, object]


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return (self.now - T0).total_seconds()

    def sleep(self, delay: timedelta) -> None:
        self.now += delay

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class FakeSigner:
    """Signer di luar proses: menandatangani dengan byte unik, atau menolak / tidak tersedia."""

    reject: str | None = None
    unavailable: bool = False
    contexts: list[SignContext] = field(default_factory=list[SignContext])
    counter: int = 0

    def pubkey(self) -> str:
        if self.unavailable:
            raise SignerUnavailableError("signer is not running (no socket)")
        return WALLET

    def sign(self, unsigned_tx_b64: str, context: SignContext) -> str:
        if self.unavailable:
            raise SignerUnavailableError("signer did not answer: TimeoutError")
        self.contexts.append(context)
        if self.reject is not None:
            raise SignerRejectedError(self.reject)
        self.counter += 1
        return signed_tx_b64(bytes([self.counter]) * 64)


@dataclass
class FakeBuilder:
    quotes: list[str] = field(default_factory=list[str])
    users: list[str] = field(default_factory=list[str])
    last_valid: int = LAST_VALID

    def build(self, raw_quote: str, user_public_key: str) -> BuiltSwap:
        self.quotes.append(raw_quote)
        self.users.append(user_public_key)
        return BuiltSwap("dW5zaWduZWQ=", self.last_valid)


@dataclass(frozen=True)
class Effect:
    """Perubahan saldo wallet bila transaksi mendarat (di luar fee)."""

    lamports: int
    usdc_units: int
    err: object = None
    jup_units: int = 0


@dataclass
class FakeChain:
    """RPC Solana palsu. `send_mode`: ok | uncertain | rejected_safe | rejected_unsafe |
    rejected_funds (preflight `insufficient_funds`, tidak diteruskan node)."""

    clock: Clock
    lamports: int = 2_000_000_000
    usdc_units: int = 100_000_000
    height: int = 900
    send_mode: str = "ok"
    land_on_send: bool = True
    next_effect: Effect | None = None
    genesis: str = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"
    landed: dict[str, Json] = field(default_factory=dict[str, Json])
    sent: list[str] = field(default_factory=list[str])
    on_send: Callable[[str], None] | None = None
    held: dict[str, Effect] = field(default_factory=dict[str, Effect])
    owners: set[str] = field(default_factory=set[str])
    jup_units: int = 0
    tx_error: Exception | None = None  # getTransaction gagal (mis. -32602 non-transient)
    wsol_units: int = 0  # wSOL di ATA wSOL wallet (0 = ATA tidak ada)
    current_slot: int = 600  # slot finalized saat ini
    unfinalized: set[str] = field(default_factory=set[str])  # belum/tidak terlihat di finalized
    account_calls: list[list[str]] = field(default_factory=list[list[str]])
    bad_ata: AccountState | None = None  # pengganti ATA USDC (mis. pemilik salah)
    finalized_calls: list[str] = field(default_factory=list[str])  # getTransaction(finalized)
    extra_units: dict[str, int] = field(default_factory=dict[str, int])  # akun token bukan ATA

    def __post_init__(self) -> None:
        self.sleep = self.clock.sleep

    # --- ConfirmationRpc ------------------------------------------------------------------

    def block_height(self, commitment: Commitment | None = None) -> int:
        return self.height

    def signature_status(self, signature: str) -> SignatureStatus | None:
        tx = self.landed.get(signature)
        if tx is None:
            return None
        meta = tx["meta"]
        assert isinstance(meta, dict)
        err = meta.get("err")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return SignatureStatus(500, "confirmed", None if err is None else str(err))  # pyright: ignore[reportUnknownArgumentType]

    def get_transaction(self, signature: str, commitment: Commitment | None = None) -> Json | None:
        if commitment == "finalized":
            self.finalized_calls.append(signature)
        if self.tx_error is not None:
            raise self.tx_error
        if commitment == "finalized" and signature in self.unfinalized:
            return None
        return self.landed.get(signature)

    def slot(self, commitment: Commitment | None = None) -> int:
        return self.current_slot

    def is_blockhash_valid(self, blockhash: str) -> bool:
        return self.height <= LAST_VALID

    # --- kirim dan saldo -------------------------------------------------------------------

    def send_transaction(self, signed_tx_b64: str) -> str:
        signature = signature_of(signed_tx_b64)
        if self.on_send is not None:
            self.on_send(signature)
        self.sent.append(signature)
        effect = self.next_effect or Effect(100_000_000, -8_330_000)  # beli 0.1 SOL
        if self.send_mode == "rejected_safe":
            raise SendRejectedError("signature_invalid", "bad", transient=False, code=-32003,
                                    signature=signature, safe_to_rebuild=True)  # fmt: skip
        if self.send_mode == "rejected_funds":
            raise SendRejectedError("insufficient_funds", "AccountNotFound", transient=False,
                                    code=-32002, signature=signature,
                                    safe_to_rebuild=False)  # fmt: skip
        if self.send_mode == "rejected_unsafe":
            self.held[signature] = effect
            raise SendRejectedError("blockhash_not_found", "x", transient=True, code=-32002,
                                    signature=signature, safe_to_rebuild=False)  # fmt: skip
        if self.land_on_send:
            self.land(signature, effect)
        else:
            self.held[signature] = effect
        if self.send_mode == "uncertain":
            raise SendUncertainError("HTTP 503", signature=signature)
        return signature

    def land(self, signature: str, effect: Effect | None = None) -> None:
        """Transaksi (mis. yang tertahan) mendarat: saldo bergerak, fee terbayar."""
        effect = effect or self.held.pop(signature)
        pre_l, pre_u, pre_j = self.lamports, self.usdc_units, self.jup_units
        ok = effect.err is None
        self.lamports += -TX_FEE + (effect.lamports if ok else 0)
        self.usdc_units += effect.usdc_units if ok else 0
        self.jup_units += effect.jup_units if ok else 0
        lamports, usdc = (pre_l, self.lamports), (pre_u, self.usdc_units)
        self.landed[signature] = swap_tx(signature, lamports, usdc, err=effect.err,
                                         jup=(pre_j, self.jup_units))  # fmt: skip

    def balance(self, pubkey: str) -> int:
        self.owners.add(pubkey)
        return self.lamports

    def token_balances(self, owner: str, mint: str) -> tuple[TokenAccount, ...]:
        """getTokenAccountsByOwner palsu: ATA + akun bukan-ATA (`extra_units`)."""
        held = {USDC_MINT: (USDC_ATA, self.usdc_units, 6), JUP_MINT: (JUP_ATA, self.jup_units, 6),
                NATIVE_MINT: ("OwnerWsolAta", self.wsol_units, 9)}  # fmt: skip
        if mint not in held:
            return ()
        address, units, decimals = held[mint]
        found = (
            [TokenAccount(address, mint, units, decimals)] if units or mint != NATIVE_MINT else []
        )
        if mint in self.extra_units:
            found.append(TokenAccount("OwnerAuxAccount", mint, self.extra_units[mint], decimals))
        return tuple(found)

    def accounts(self, pubkeys: Sequence[str]) -> tuple[AccountState | None, ...]:
        """getMultipleAccounts palsu; alamat pertama = wallet (urutan yang dipakai venue).
        ATA USDC selalu ada; ATA JUP/wSOL hanya bila saldonya > 0."""
        self.account_calls.append(list(pubkeys))
        wallet = pubkeys[0]
        token = signer_schema.TOKEN
        usdc_ata = ata_address(wallet, USDC_MINT, token)
        atas = {
            ata_address(wallet, JUP_MINT, token): (JUP_MINT, self.jup_units, 6),
            ata_address(wallet, NATIVE_MINT, token): (NATIVE_MINT, self.wsol_units, 9),
        }
        found: list[AccountState | None] = []
        for address in pubkeys:
            if address == wallet:
                found.append(AccountState(wallet, self.lamports, SYSTEM_PROGRAM, None, None))
            elif address == usdc_ata:
                found.append(self.bad_ata or _ata(address, (USDC_MINT, self.usdc_units, 6), wallet))
            elif address in atas and atas[address][1] > 0:
                found.append(_ata(address, atas[address], wallet))
            else:
                found.append(None)
        return tuple(found)

    def genesis_hash(self) -> str:
        return self.genesis


def _ata(address: str, holding: tuple[str, int, int], wallet: str) -> AccountState:
    mint, units, decimals = holding
    account = TokenAccount(address, mint, units, decimals)
    return AccountState(address, 2_039_280, signer_schema.TOKEN, account, wallet)


def swap_tx(
    signature: str,
    lamports: tuple[int, int],
    usdc: tuple[int, int],
    *,
    err: object = None,
    jup: tuple[int, int] = (0, 0),
) -> Json:
    """Transaksi jsonParsed: wallet (fee payer) dan ATA USDC-nya, dengan saldo sebelum/sesudah."""
    keys = [
        {"pubkey": WALLET, "signer": True, "source": "transaction", "writable": True},
        {"pubkey": USDC_ATA, "signer": False, "source": "transaction", "writable": True},
        {"pubkey": JUP_ATA, "signer": False, "source": "transaction", "writable": True},
    ]
    meta: Json = {
        "err": err, "fee": TX_FEE, "innerInstructions": [], "logMessages": [],
        "preBalances": [lamports[0], 2_039_280, 2_039_280],
        "postBalances": [lamports[1], 2_039_280, 2_039_280],
        "preTokenBalances": [token_balance(1, USDC_MINT, WALLET, str(usdc[0]), 6, 0.0),
                             token_balance(2, JUP_MINT, WALLET, str(jup[0]), 6, 0.0)],
        "postTokenBalances": [token_balance(1, USDC_MINT, WALLET, str(usdc[1]), 6, 0.0),
                              token_balance(2, JUP_MINT, WALLET, str(jup[1]), 6, 0.0)],
    }  # fmt: skip
    return {
        "meta": meta, "slot": 501,
        "transaction": {"message": {"accountKeys": keys, "instructions": []},
                        "signatures": [signature]},
    }  # fmt: skip


def sig(counter: int) -> str:
    return b58encode(bytes([counter]) * 64)


__all__ = ["NATIVE_MINT"]
