"""Pembuat transaksi uji dengan solders. Semua keypair dibuat di test (bukan kunci nyata)."""

import base64
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.compute_budget import set_compute_unit_limit, set_compute_unit_price
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message, MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

from taos.config.signer_schema import SignerConfig, SignerMintConfig
from taos.signer import programs as p
from taos.signer.protocol import SignContext
from taos.signer.quotes import ReferenceQuoteError

USDC = Pubkey.from_string("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")
WSOL = p.WRAPPED_SOL_MINT
BLOCKHASH = Hash.new_unique()


def ata(owner: Pubkey, mint: Pubkey, program: Pubkey = p.TOKEN) -> Pubkey:
    seeds = [bytes(owner), bytes(program), bytes(mint)]
    return Pubkey.find_program_address(seeds, p.ASSOCIATED_TOKEN)[0]


def signer_config(**overrides: object) -> SignerConfig:
    base: dict[str, object] = {
        "mints": {
            "SOL": SignerMintConfig(
                mint=str(WSOL),
                decimals=9,
                max_in_per_tx=Decimal("0.5"),
                max_in_per_day=Decimal("1"),
            ),
            "USDC": SignerMintConfig(
                mint=str(USDC),
                decimals=6,
                max_in_per_tx=Decimal("50"),
                max_in_per_day=Decimal("100"),
            ),
        },
        "max_compute_unit_price_micro_lamports": 100_000,
        "allow_swap": True,
    }
    return SignerConfig.model_validate({**base, **overrides})


def signer_config_with(extra_mint: Pubkey, **overrides: object) -> SignerConfig:
    """Config uji dengan satu mint terdaftar tambahan."""
    mints = dict(signer_config().mints)
    mints["EXTRA"] = SignerMintConfig(
        mint=str(extra_mint),
        decimals=5,
        max_in_per_tx=Decimal(1000),
        max_in_per_day=Decimal(1000),
    )
    return signer_config(mints=mints, **overrides)


def cu_limit(units: int = 300_000) -> Instruction:
    return set_compute_unit_limit(units)


def cu_price(micro_lamports: int = 50_000) -> Instruction:
    return set_compute_unit_price(micro_lamports)


def create_ata(wallet: Pubkey, mint: Pubkey, owner: Pubkey | None = None) -> Instruction:
    owner = owner or wallet
    return Instruction(
        p.ASSOCIATED_TOKEN,
        bytes([p.ATA_CREATE_IDEMPOTENT]),
        [
            AccountMeta(wallet, is_signer=True, is_writable=True),
            AccountMeta(ata(owner, mint), is_signer=False, is_writable=True),
            AccountMeta(owner, is_signer=False, is_writable=False),
            AccountMeta(mint, is_signer=False, is_writable=False),
            AccountMeta(p.SYSTEM, is_signer=False, is_writable=False),
            AccountMeta(p.TOKEN, is_signer=False, is_writable=False),
        ],
    )


def sol_transfer(source: Pubkey, target: Pubkey, lamports: int) -> Instruction:
    return transfer(TransferParams(from_pubkey=source, to_pubkey=target, lamports=lamports))


def sync_native(account: Pubkey) -> Instruction:
    return Instruction(
        p.TOKEN, bytes([p.TOKEN_SYNC_NATIVE]), [AccountMeta(account, False, is_writable=True)]
    )


def close_account(account: Pubkey, destination: Pubkey, owner: Pubkey) -> Instruction:
    return Instruction(
        p.TOKEN,
        bytes([p.TOKEN_CLOSE]),
        [
            AccountMeta(account, is_signer=False, is_writable=True),
            AccountMeta(destination, is_signer=False, is_writable=True),
            AccountMeta(owner, is_signer=True, is_writable=False),
        ],
    )


def token_transfer(source: Pubkey, destination: Pubkey, owner: Pubkey, amount: int) -> Instruction:
    return Instruction(
        p.TOKEN,
        bytes([p.TOKEN_TRANSFER]) + struct.pack("<Q", amount),
        [
            AccountMeta(source, is_signer=False, is_writable=True),
            AccountMeta(destination, is_signer=False, is_writable=True),
            AccountMeta(owner, is_signer=True, is_writable=False),
        ],
    )


@dataclass(frozen=True)
class Route:
    """Instruksi `shared_accounts_route` Jupiter v6 (urutan akun dari IDL)."""

    wallet: Pubkey
    input_mint: Pubkey
    output_mint: Pubkey
    in_amount: int
    quoted_out: int
    slippage_bps: int = 50
    platform_fee_bps: int = 0
    source: Pubkey | None = None
    destination: Pubkey | None = None
    discriminator: bytes = p.JUPITER_SHARED_ROUTE
    pool_accounts: tuple[Pubkey, ...] = field(default_factory=tuple)
    route_plan: bytes = field(default_factory=lambda: plan(WHIRLPOOL_STEP))
    trailing: bytes = b""
    platform_fee_account: Pubkey = p.JUPITER_V6

    def args(self) -> bytes:
        tail = struct.pack(
            "<QQHB", self.in_amount, self.quoted_out, self.slippage_bps, self.platform_fee_bps
        )
        return self.discriminator + bytes([3]) + self.route_plan + tail + self.trailing

    def instruction(self) -> Instruction:
        data = self.args()
        metas = [
            AccountMeta(p.TOKEN, False, False),
            AccountMeta(_PROGRAM_AUTHORITY, False, False),
            AccountMeta(self.wallet, is_signer=True, is_writable=False),
            AccountMeta(self.source or ata(self.wallet, self.input_mint), False, True),
            AccountMeta(_PROGRAM_SOURCE, False, True),
            AccountMeta(_PROGRAM_DEST, False, True),
            AccountMeta(self.destination or ata(self.wallet, self.output_mint), False, True),
            AccountMeta(self.input_mint, False, False),
            AccountMeta(self.output_mint, False, False),
            AccountMeta(self.platform_fee_account, False, False),
            AccountMeta(p.JUPITER_V6, False, False),
            AccountMeta(_EVENT_AUTHORITY, False, False),
            AccountMeta(p.JUPITER_V6, False, False),
            *(AccountMeta(acc, False, True) for acc in self.pool_accounts),
        ]
        return Instruction(p.JUPITER_V6, data, metas)


# Langkah route_plan: tag varian Swap, payload, percent, input_index, output_index.
WHIRLPOOL_STEP = bytes([17, 1, 100, 0, 1])


def plan(*steps: bytes) -> bytes:
    return struct.pack("<I", len(steps)) + b"".join(steps)


_PROGRAM_AUTHORITY = Pubkey.new_unique()
_PROGRAM_SOURCE = Pubkey.new_unique()
_PROGRAM_DEST = Pubkey.new_unique()
_EVENT_AUTHORITY = Pubkey.new_unique()


def sol_to_usdc(
    wallet: Pubkey, in_amount: int = 100_000_000, pool_accounts: tuple[Pubkey, ...] = ()
) -> list[Instruction]:
    """Bentuk swap Jupiter SOL→USDC dengan wrap/unwrap wSOL."""
    wsol_ata = ata(wallet, WSOL)
    swap = Route(wallet, WSOL, USDC, in_amount, 15_000_000, pool_accounts=pool_accounts)
    return [
        cu_limit(),
        cu_price(),
        create_ata(wallet, WSOL),
        sol_transfer(wallet, wsol_ata, in_amount),
        sync_native(wsol_ata),
        create_ata(wallet, USDC),
        swap.instruction(),
        close_account(wsol_ata, wallet, wallet),
    ]


def swap_context(in_amount: int = 100_000_000, min_out: int = 14_000_000, **kw: str) -> SignContext:
    return SignContext(
        purpose="swap",
        input_mint=kw.get("input_mint", str(WSOL)),
        output_mint=kw.get("output_mint", str(USDC)),
        in_amount=in_amount,
        min_out_amount=min_out,
    )


def self_context(lamports: int = 1_000_000) -> SignContext:
    return SignContext("transfer_self", str(WSOL), str(WSOL), lamports, 0)


def encode_v0(
    payer: Pubkey,
    instructions: Sequence[Instruction],
    tables: Sequence[AddressLookupTableAccount] = (),
) -> str:
    message = MessageV0.try_compile(payer, list(instructions), list(tables), BLOCKHASH)
    return _encode(message)


def encode_legacy(payer: Pubkey, instructions: Sequence[Instruction]) -> str:
    return _encode(Message.new_with_blockhash(list(instructions), payer, BLOCKHASH))


def _encode(message: Message | MessageV0) -> str:
    slots = [Signature.default()] * message.header.num_required_signatures
    tx = VersionedTransaction.populate(message, slots)
    return base64.b64encode(bytes(tx)).decode()


def decode(signed_b64: str) -> VersionedTransaction:
    return VersionedTransaction.from_bytes(base64.b64decode(signed_b64))


def new_wallet() -> Keypair:
    return Keypair()


class FakeQuotes:
    """Quote acuan tetap; mencatat permintaan, bisa disetel gagal."""

    def __init__(self, out_amount: int = 15_000_000, *, fail: bool = False) -> None:
        self.out_amount = out_amount
        self.fail = fail
        self.calls: list[tuple[str, str, int]] = []

    def reference_out(self, input_mint: str, output_mint: str, in_amount: int) -> int:
        self.calls.append((input_mint, output_mint, in_amount))
        if self.fail:
            raise ReferenceQuoteError("reference quote unavailable")
        return self.out_amount


OTHER = Pubkey.new_unique()
