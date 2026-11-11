"""Aturan per program untuk instruksi tingkat atas. Instruksi yang tidak dikenali = tolak.

Setiap pemeriksa mengembalikan `Effect` (apa yang dilakukan instruksi itu terhadap nilai),
dijumlahkan oleh `policy`. Akun yang menentukan ke mana nilai pergi wajib statis (bukan ALT).
"""

import struct
from dataclasses import dataclass
from typing import Literal

from solders.instruction import CompiledInstruction
from solders.pubkey import Pubkey

from taos.signer import programs as p
from taos.signer.protocol import Purpose
from taos.signer.txview import PolicyViolation, TxView

EffectKind = Literal["cu_limit", "cu_price", "lamports", "token", "ata", "swap"]
_BPS = 10_000


@dataclass(frozen=True)
class Effect:
    kind: EffectKind
    amount: int = 0
    min_out: int = 0


@dataclass(frozen=True)
class Scope:
    """Fakta yang dibutuhkan aturan: wallet, tujuan, dan akun token milik wallet."""

    wallet: Pubkey
    purpose: Purpose
    input_mint: Pubkey
    output_mint: Pubkey
    input_atas: frozenset[Pubkey]
    output_atas: frozenset[Pubkey]
    owned_token_accounts: frozenset[Pubkey]
    max_cu_price: int
    max_cu_limit: int


def wallet_atas(wallet: Pubkey, mint: Pubkey) -> frozenset[Pubkey]:
    """ATA wallet untuk mint itu di Token dan Token-2022 (program mint tidak diketahui offline)."""
    return frozenset(_ata(wallet, mint, program) for program in p.TOKEN_PROGRAMS)


def _ata(wallet: Pubkey, mint: Pubkey, token_program: Pubkey) -> Pubkey:
    seeds = [bytes(wallet), bytes(token_program), bytes(mint)]
    return Pubkey.find_program_address(seeds, p.ASSOCIATED_TOKEN)[0]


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
        wraps = scope.input_mint == p.WRAPPED_SOL_MINT and target in scope.input_atas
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
    _require(
        view.static_account(ix, 1) in scope.owned_token_accounts,
        "ATA is not the wallet's account for an allowed mint",
    )
    return Effect("ata")


# --- Token / Token-2022 --------------------------------------------------------------------


def check_token(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    data = _data(ix)
    tag = data[0] if data else -1
    owned = scope.owned_token_accounts
    if tag == p.TOKEN_SYNC_NATIVE:
        _require(view.static_account(ix, 0) in owned, "sync-native on a foreign account")
    elif tag == p.TOKEN_CLOSE:
        _require(view.static_account(ix, 0) in owned, "close of a foreign token account")
        _require(view.static_account(ix, 1) == scope.wallet, "close-account rent goes elsewhere")
        _require(view.static_account(ix, 2) == scope.wallet, "close-account owner is not wallet")
    elif tag in (p.TOKEN_TRANSFER, p.TOKEN_TRANSFER_CHECKED):
        dest, owner = (1, 2) if tag == p.TOKEN_TRANSFER else (2, 3)
        _require(view.static_account(ix, dest) in owned, "token transfer to a foreign account")
        _require(view.static_account(ix, owner) == scope.wallet, "token transfer owner mismatch")
    else:
        raise PolicyViolation("token instruction not allowed")
    return Effect("token")


# --- Jupiter v6 ----------------------------------------------------------------------------


def check_jupiter(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    _require(scope.purpose == "swap", "Jupiter instruction in a non-swap transaction")
    data = _data(ix)
    head = data[:8]
    if head == p.JUPITER_ROUTE:
        _check_route_accounts(view, ix, scope)
        fixed = 8 + 4
    elif head == p.JUPITER_SHARED_ROUTE:
        _check_shared_route_accounts(view, ix, scope)
        fixed = 8 + 1 + 4
    else:
        raise PolicyViolation("Jupiter instruction variant not allowed (exact-in route only)")
    _require(len(data) >= fixed + p.JUPITER_TAIL_LEN, "Jupiter instruction data too short")
    in_amount, quoted_out, slippage_bps, fee_bps = struct.unpack(
        "<QQHB", data[-p.JUPITER_TAIL_LEN :]
    )
    _require(fee_bps == 0, "Jupiter platform fee is not allowed")
    _require(slippage_bps <= _BPS, "Jupiter slippage is out of range")
    min_out = quoted_out * (_BPS - slippage_bps) // _BPS
    return Effect("swap", in_amount, min_out)


def _check_route_accounts(view: TxView, ix: CompiledInstruction, scope: Scope) -> None:
    _require(view.static_account(ix, p.ROUTE_AUTHORITY) == scope.wallet, "swap authority mismatch")
    _require(
        view.static_account(ix, p.ROUTE_SOURCE) in scope.input_atas,
        "swap source is not the wallet's account for input_mint",
    )
    _require(
        view.static_account(ix, p.ROUTE_USER_DEST) in scope.output_atas,
        "swap destination is not the wallet's account for output_mint",
    )
    # Akun opsional Anchor yang kosong diisi alamat program itu sendiri.
    dest = view.static_account(ix, p.ROUTE_DEST)
    _require(
        dest == p.JUPITER_V6 or dest in scope.output_atas,
        "swap destination is not the wallet's account for output_mint",
    )
    _check_optional_mint(view, ix, p.ROUTE_DEST_MINT, scope.output_mint)


def _check_shared_route_accounts(view: TxView, ix: CompiledInstruction, scope: Scope) -> None:
    _require(view.static_account(ix, p.SHARED_AUTHORITY) == scope.wallet, "swap authority mismatch")
    _require(
        view.static_account(ix, p.SHARED_SOURCE) in scope.input_atas,
        "swap source is not the wallet's account for input_mint",
    )
    _require(
        view.static_account(ix, p.SHARED_DEST) in scope.output_atas,
        "swap destination is not the wallet's account for output_mint",
    )
    _check_optional_mint(view, ix, p.SHARED_SOURCE_MINT, scope.input_mint)
    _check_optional_mint(view, ix, p.SHARED_DEST_MINT, scope.output_mint)


def _check_optional_mint(
    view: TxView, ix: CompiledInstruction, position: int, expected: Pubkey
) -> None:
    # Mint boleh dari ALT: sumber/tujuan statis adalah ATA yang diturunkan dari mint yang
    # dinyatakan, jadi mint sudah terikat lewat alamat ATA itu.
    mint = view.optional_static_account(ix, position)
    _require(mint is None or mint == expected, "declared mint does not match the transaction")
