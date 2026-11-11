"""Aturan instruksi route Jupiter v6 atas daftar akun yang sudah di-resolve penuh (ALT dibaca).

Urutan pemeriksaan (review #133 C2, MEDIUM-1, LOW-1):
1. akun tetap: authority = wallet, sumber/tujuan = ATA wallet untuk mint yang dinyatakan,
   mint = yang dinyatakan, platform fee kosong; `shared_accounts_route` juga: program authority =
   PDA ["authority", [id]] Jupiter dan akun program sumber/tujuan = ATA PDA itu untuk mint
   input/output;
2. tidak ada ATA wallet (Token/Token-2022) untuk mint lain di mana pun di instruksi;
3. remaining accounts dipotong per langkah route_plan (`jupiter.SwapVariant`), habis tepat;
   akun pertama tiap leg = program AMM resmi varian itu;
4. wallet hanya boleh di posisi authority Jupiter dan (route biasa) posisi authority leg;
   authority leg = wallet (route) atau PDA Jupiter (shared), dan di route biasa akun token user
   tiap leg hanya ATA input/output wallet.
"""

from dataclasses import dataclass

from solders.instruction import CompiledInstruction
from solders.pubkey import Pubkey

from taos.signer import jupiter
from taos.signer import programs as p
from taos.signer.rules import Effect, Scope
from taos.signer.txview import PolicyViolation, TxView


@dataclass(frozen=True)
class Leg:
    variant: jupiter.SwapVariant
    start: int  # posisi akun program AMM di instruksi Jupiter
    end: int  # eksklusif


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise PolicyViolation(reason)


def check_jupiter(view: TxView, ix: CompiledInstruction, scope: Scope) -> Effect:
    _require(scope.purpose == "swap", "Jupiter instruction in a non-swap transaction")
    route = jupiter.decode_route(bytes(ix.data))
    accounts = view.accounts(ix)
    if route.shared:
        _check_shared_fixed(view, ix, scope, route, accounts)
    else:
        _check_route_fixed(view, ix, scope, accounts)
    _check_no_foreign_accounts(accounts, scope)
    fixed = p.SHARED_FIXED_ACCOUNTS if route.shared else p.ROUTE_FIXED_ACCOUNTS
    legs = split_legs(accounts, fixed, route.steps)
    _check_wallet_positions(accounts, scope.wallet, _wallet_positions(route, legs))
    for leg in legs:
        _check_leg(accounts, leg, scope, route)
    return Effect("swap", route.in_amount, route.min_out)


def _check_route_fixed(
    view: TxView, ix: CompiledInstruction, scope: Scope, accounts: tuple[Pubkey, ...]
) -> None:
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
    _require(
        view.static_account(ix, p.ROUTE_DEST) in (p.JUPITER_V6, scope.output_ata),
        "swap destination is not the wallet's account for output_mint",
    )
    _check_mint(accounts, p.ROUTE_DEST_MINT, scope.output_mint)
    _check_no_fee_account(view, ix, p.ROUTE_PLATFORM_FEE)


def _check_shared_fixed(
    view: TxView,
    ix: CompiledInstruction,
    scope: Scope,
    route: jupiter.JupiterRoute,
    accounts: tuple[Pubkey, ...],
) -> None:
    _require(view.static_account(ix, p.SHARED_AUTHORITY) == scope.wallet, "swap authority mismatch")
    _require(
        view.static_account(ix, p.SHARED_SOURCE) == scope.input_ata,
        "swap source is not the wallet's account for input_mint",
    )
    _require(
        view.static_account(ix, p.SHARED_DEST) == scope.output_ata,
        "swap destination is not the wallet's account for output_mint",
    )
    _check_mint(accounts, p.SHARED_SOURCE_MINT, scope.input_mint)
    _check_mint(accounts, p.SHARED_DEST_MINT, scope.output_mint)
    _check_no_fee_account(view, ix, p.SHARED_PLATFORM_FEE)
    authority = p.jupiter_program_authority(route.authority_id)
    _require(
        _at(accounts, p.SHARED_PROGRAM_AUTHORITY) == authority,
        "Jupiter program authority does not match the route id",
    )
    _require(
        _at(accounts, p.SHARED_PROGRAM_SOURCE)
        == p.ata_address(authority, scope.input_mint, scope.input_program),
        "Jupiter program source account is not the program authority's input_mint account",
    )
    _require(
        _at(accounts, p.SHARED_PROGRAM_DEST)
        == p.ata_address(authority, scope.output_mint, scope.output_program),
        "Jupiter program destination account is not the program authority's output_mint account",
    )


def _at(accounts: tuple[Pubkey, ...], position: int) -> Pubkey:
    if position >= len(accounts):
        raise PolicyViolation("instruction has too few accounts")
    return accounts[position]


def _check_mint(accounts: tuple[Pubkey, ...], position: int, expected: Pubkey) -> None:
    _require(_at(accounts, position) == expected, "declared mint does not match the transaction")


def _check_no_fee_account(view: TxView, ix: CompiledInstruction, position: int) -> None:
    _require(
        view.static_account(ix, position) == p.JUPITER_V6,
        "Jupiter platform fee account must be empty",
    )


def _check_no_foreign_accounts(accounts: tuple[Pubkey, ...], scope: Scope) -> None:
    for account in accounts:
        _require(
            account not in scope.foreign_accounts,
            "Jupiter route touches another token account of the wallet",
        )


def split_legs(
    accounts: tuple[Pubkey, ...], fixed: int, steps: tuple[jupiter.RouteStep, ...]
) -> tuple[Leg, ...]:
    """Potong remaining accounts per langkah; sisa akun atau leg terpotong = tolak."""
    legs: list[Leg] = []
    start = fixed
    for step in steps:
        variant = jupiter.SWAP_VARIANTS[step.variant]
        end = start + variant.accounts
        _require(end <= len(accounts), "Jupiter route has too few accounts for its steps")
        if variant.variable:
            end = _terminator(accounts, end, variant.name)
        legs.append(Leg(variant, start, end))
        start = end
    _require(start == len(accounts), "Jupiter route has accounts outside its route steps")
    return tuple(legs)


def _terminator(accounts: tuple[Pubkey, ...], start: int, name: str) -> int:
    for position in range(start, len(accounts)):
        if accounts[position] == p.JUPITER_V6:
            return position + 1
    raise PolicyViolation(f"Jupiter {name} step is not terminated")


def _wallet_positions(route: jupiter.JupiterRoute, legs: tuple[Leg, ...]) -> frozenset[int]:
    if route.shared:
        return frozenset({p.SHARED_AUTHORITY})
    return frozenset({p.ROUTE_AUTHORITY, *(leg.start + leg.variant.authority for leg in legs)})


def _check_wallet_positions(
    accounts: tuple[Pubkey, ...], wallet: Pubkey, allowed: frozenset[int]
) -> None:
    for position, account in enumerate(accounts):
        _require(
            account != wallet or position in allowed,
            f"signer wallet appears at Jupiter account {position}, which is not an authority",
        )


def _check_leg(
    accounts: tuple[Pubkey, ...], leg: Leg, scope: Scope, route: jupiter.JupiterRoute
) -> None:
    variant = leg.variant
    _require(
        accounts[leg.start] == variant.program,
        f"Jupiter {variant.name} step does not call the official {variant.name} program",
    )
    authority = accounts[leg.start + variant.authority]
    if route.shared:
        expected = p.jupiter_program_authority(route.authority_id)
        _require(authority == expected, f"Jupiter {variant.name} step authority mismatch")
        return
    _require(authority == scope.wallet, f"Jupiter {variant.name} step authority mismatch")
    own = (scope.input_ata, scope.output_ata)
    for offset in variant.user_accounts:
        _require(
            accounts[leg.start + offset] in own,
            f"Jupiter {variant.name} step uses a token account other than input/output",
        )
