"""Aturan per program untuk instruksi tingkat atas. Instruksi yang tidak dikenali = tolak.

Setiap pemeriksa mengembalikan `Effect` (apa yang dilakukan instruksi itu terhadap nilai),
dijumlahkan oleh `policy`. Akun yang menentukan ke mana nilai pergi wajib statis (bukan ALT).
"""

import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from solders.instruction import CompiledInstruction
from solders.pubkey import Pubkey

from taos.signer import jupiter
from taos.signer import programs as p
from taos.signer.protocol import Purpose
from taos.signer.txview import PolicyViolation, TxView

EffectKind = Literal["cu_limit", "cu_price", "lamports", "token", "ata", "swap"]


@dataclass(frozen=True)
class Effect:
    kind: EffectKind
    amount: int = 0
    min_out: int = 0


@dataclass(frozen=True)
class Scope:
    """Fakta yang dibutuhkan aturan: wallet, tujuan, dan akun token milik wallet.

    `token_accounts` per program token: ATA wallet untuk mint terdaftar (Token-2022 hanya untuk
    mint bertanda `token_2022`). `foreign_accounts`: ATA wallet untuk mint lain yang terlihat
    (terdaftar atau di kunci statis) — tidak boleh disentuh route Jupiter.
    """

    wallet: Pubkey
    purpose: Purpose
    input_mint: Pubkey
    output_mint: Pubkey
    input_ata: Pubkey
    output_ata: Pubkey
    token_accounts: dict[Pubkey, frozenset[Pubkey]]
    ata_mints: dict[Pubkey, Pubkey]
    foreign_accounts: frozenset[Pubkey]
    max_cu_price: int
    max_cu_limit: int


def ata_address(wallet: Pubkey, mint: Pubkey, token_program: Pubkey) -> Pubkey:
    seeds = [bytes(wallet), bytes(token_program), bytes(mint)]
    return Pubkey.find_program_address(seeds, p.ASSOCIATED_TOKEN)[0]


def wallet_atas(wallet: Pubkey, mint: Pubkey) -> frozenset[Pubkey]:
    """ATA wallet untuk mint itu di Token dan Token-2022."""
    return frozenset(ata_address(wallet, mint, program) for program in p.TOKEN_PROGRAMS)


def _data(ix: CompiledInstruction) -> bytes:
    return bytes(ix.data)


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise PolicyViolation(reason)


# --- Compute Budget ------------------------------------------------------------------------


def check_compute_budget(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    del view
    data = _data(ix)
    if len(data) == 5 and data[0] == p.CB_SET_LIMIT:
        units = struct.unpack_from("<I", data, 1)[0]
        _require(units <= scope.max_cu_limit, f"compute unit limit {units} exceeds the maximum")
        return Effect("cu_limit", units)
    if len(data) == 9 and data[0] == p.CB_SET_PRICE:
        price = struct.unpack_from("<Q", data, 1)[0]
        _require(
            price <= scope.max_cu_price,
            f"compute unit price {price} exceeds the maximum {scope.max_cu_price}",
        )
        return Effect("cu_price", price)
    raise PolicyViolation("compute budget instruction not allowed")


# --- System --------------------------------------------------------------------------------


def check_system(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    data = _data(ix)
    _require(
        len(data) == 12 and struct.unpack_from("<I", data)[0] == p.SYSTEM_TRANSFER,
        "system instruction not allowed (only transfer)",
    )
    source = view.static_account(ix, 0)
    target = view.static_account(ix, 1)
    _require(source == scope.wallet, "system transfer must come from the signer wallet")
    if scope.purpose == "transfer_self":
        _require(target == scope.wallet, "SOL transfer target is not the signer wallet")
    else:
        # wSOL selalu mint program Token, jadi target wrap hanya ATA Token-nya (M4).
        wraps = scope.input_mint == p.WRAPPED_SOL_MINT and target == scope.input_ata
        _require(wraps, "SOL transfer target is not the wallet's own wSOL account")
    return Effect("lamports", struct.unpack_from("<Q", data, 4)[0])


# --- Associated Token Account --------------------------------------------------------------


def check_ata(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    data = _data(ix)
    _require(
        data in (b"", bytes([p.ATA_CREATE]), bytes([p.ATA_CREATE_IDEMPOTENT])),
        "associated token instruction not allowed (only create)",
    )
    _require(view.static_account(ix, 0) == scope.wallet, "ATA payer is not the signer wallet")
    _require(view.static_account(ix, 2) == scope.wallet, "ATA owner is not the signer wallet")
    program = view.static_account(ix, 5)
    _require(
        view.static_account(ix, 1) in scope.token_accounts.get(program, frozenset()),
        "ATA is not the wallet's account for an allowed mint",
    )
    return Effect("ata")


# --- Token / Token-2022 --------------------------------------------------------------------


def check_token(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    data = _data(ix)
    tag = data[0] if data else -1
    program = view.program_id(ix)
    owned = scope.token_accounts.get(program, frozenset())
    note = " (Token-2022 needs a mint marked token_2022)" if program == p.TOKEN_2022 else ""

    def mine(position: int, what: str) -> Pubkey:
        account = view.static_account(ix, position)
        _require(account in owned, what + note)
        return account

    if tag == p.TOKEN_SYNC_NATIVE:
        mine(0, "sync-native on a foreign account")
    elif tag == p.TOKEN_CLOSE:
        mine(0, "close of a foreign token account")
        _require(view.static_account(ix, 1) == scope.wallet, "close-account rent goes elsewhere")
        _require(view.static_account(ix, 2) == scope.wallet, "close-account owner is not wallet")
    elif tag in (p.TOKEN_TRANSFER, p.TOKEN_TRANSFER_CHECKED):
        _check_token_transfer(view, ix, scope, tag, mine)
    else:
        raise PolicyViolation("token instruction not allowed" + note)
    return Effect("token")


def _check_token_transfer(
    view: TxView,
    ix: CompiledInstruction,
    scope: Scope,
    tag: int,
    mine: Callable[[int, str], Pubkey],
) -> None:
    dest, owner = (1, 2) if tag == p.TOKEN_TRANSFER else (2, 3)
    source = mine(0, "token transfer source is not the wallet's account")
    destination = mine(dest, "token transfer to a foreign account")
    _require(view.static_account(ix, owner) == scope.wallet, "token transfer owner mismatch")
    _require(
        scope.ata_mints[source] == scope.ata_mints[destination],
        "token transfer mint does not match between accounts",
    )
    if tag == p.TOKEN_TRANSFER_CHECKED:
        _require(
            view.static_account(ix, 1) == scope.ata_mints[source],
            "token transfer mint does not match the source account",
        )


# --- Jupiter v6 ----------------------------------------------------------------------------


def check_jupiter(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    _require(scope.purpose == "swap", "Jupiter instruction in a non-swap transaction")
    route = jupiter.decode_route(_data(ix))
    if route.shared:
        _check_shared_route_accounts(view, ix, scope)
    else:
        _check_route_accounts(view, ix, scope)
    _check_no_foreign_accounts(view, ix, scope)
    return Effect("swap", route.in_amount, route.min_out)


def _check_route_accounts(view: TxView, ix: CompiledInstruction, scope: Scope) -> None:
    _require(view.static_account(ix, p.ROUTE_AUTHORITY) == scope.wallet, "swap authority mismatch")
    _require(
        view.static_account(ix, p.ROUTE_SOURCE) == scope.input_ata,
        "swap source is not the wallet's account for input_mint",
    )
    _require(
        view.static_account(ix, p.ROUTE_USER_DEST) == scope.output_ata,
        "swap destination is not the wallet's account for output_mint",
    )
    # Akun opsional Anchor yang kosong diisi alamat program itu sendiri.
    dest = view.static_account(ix, p.ROUTE_DEST)
    _require(
        dest in (p.JUPITER_V6, scope.output_ata),
        "swap destination is not the wallet's account for output_mint",
    )
    _check_optional_mint(view, ix, p.ROUTE_DEST_MINT, scope.output_mint)
    _check_no_fee_account(view, ix, p.ROUTE_PLATFORM_FEE)


def _check_shared_route_accounts(view: TxView, ix: CompiledInstruction, scope: Scope) -> None:
    _require(view.static_account(ix, p.SHARED_AUTHORITY) == scope.wallet, "swap authority mismatch")
    _require(
        view.static_account(ix, p.SHARED_SOURCE) == scope.input_ata,
        "swap source is not the wallet's account for input_mint",
    )
    _require(
        view.static_account(ix, p.SHARED_DEST) == scope.output_ata,
        "swap destination is not the wallet's account for output_mint",
    )
    _check_optional_mint(view, ix, p.SHARED_SOURCE_MINT, scope.input_mint)
    _check_optional_mint(view, ix, p.SHARED_DEST_MINT, scope.output_mint)
    _check_no_fee_account(view, ix, p.SHARED_PLATFORM_FEE)


def _check_no_fee_account(view: TxView, ix: CompiledInstruction, position: int) -> None:
    _require(
        view.static_account(ix, position) == p.JUPITER_V6,
        "Jupiter platform fee account must be empty",
    )


def _check_optional_mint(
    view: TxView, ix: CompiledInstruction, position: int, expected: Pubkey
) -> None:
    # Mint boleh dari ALT: sumber/tujuan statis adalah ATA yang diturunkan dari mint yang
    # dinyatakan, jadi mint sudah terikat lewat alamat ATA itu.
    mint = view.optional_static_account(ix, position)
    _require(mint is None or mint == expected, "declared mint does not match the transaction")


def _check_no_foreign_accounts(view: TxView, ix: CompiledInstruction, scope: Scope) -> None:
    """Wallet sebagai authority boleh mendebit akun tokennya; hanya ATA input/output yang boleh.

    Wallet sendiri boleh muncul (AMM seperti Whirlpool memakainya sebagai authority leg).
    """
    for position in range(view.account_count(ix)):
        account = view.optional_static_account(ix, position)
        _require(
            account not in scope.foreign_accounts,
            "Jupiter route touches another token account of the wallet",
        )
