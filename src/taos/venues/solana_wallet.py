"""Saldo wallet venue Solana live dalam SATU panggilan RPC (review keamanan #130, butir 1 dan 4).

Sebelumnya `balances()` memanggil RPC sekali per token terdaftar pada setiap rekonsiliasi dan
exit. Sekarang: alamat wallet + ATA (Associated Token Account) wallet untuk setiap mint terdaftar
(program Token DAN Token-2022, karena mint bisa milik salah satunya) dibaca dengan satu
`getMultipleAccounts`. ATA yang belum ada = saldo 0. Jumlah token dari `tokenAmount.amount`
(string bilangan bulat) + `decimals`, eksak ke `Decimal`, tanpa float.

SOL = lamport native wallet + wSOL di ATA wSOL milik wallet. Swap Jupiter membungkus/membuka SOL
lewat ATA itu, dan fill sudah menghitung wSOL sebagai SOL (`solana_fills`), jadi saldo yang
dibandingkan rekonsiliasi harus memakai definisi yang sama.

Batas yang diketahui: token di akun token BUKAN ATA (akun bantu yang dibuat manual) tidak
terbaca. TAOS sendiri hanya memakai ATA; token yang dipindah operator ke akun lain tampil sebagai
selisih rekonsiliasi (terlihat, tidak diam-diam). Setiap ATA yang ada diverifikasi: program
pemilik = program asal derivasinya, mint, pemilik akun token = wallet, decimals = registry.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from solders.pubkey import Pubkey

from taos.config import signer_schema
from taos.domain.onchain import NATIVE_SOL_MINT, Token, from_units
from taos.domain.types import Balance
from taos.venues.base import VenueError
from taos.venues.solana_codec import SOL_DECIMALS, AccountState, TokenAccount

TOKEN_PROGRAMS = (signer_schema.TOKEN, signer_schema.TOKEN_2022)
_ASSOCIATED_TOKEN = Pubkey.from_string(signer_schema.ASSOCIATED_TOKEN)


class AccountsRpc(Protocol):
    def accounts(self, pubkeys: Sequence[str]) -> tuple[AccountState | None, ...]: ...


class OwnerTokensRpc(AccountsRpc, Protocol):
    def token_balances(self, owner: str, mint: str) -> tuple[TokenAccount, ...]: ...


@dataclass(frozen=True)
class _Slot:
    symbol: str
    token: Token
    program: str
    address: str


def ata_address(wallet: str, mint: str, program: str) -> str:
    """ATA = PDA [wallet, program token, mint] milik program Associated Token."""
    seeds = [bytes(Pubkey.from_string(s)) for s in (wallet, program, mint)]
    return str(Pubkey.find_program_address(seeds, _ASSOCIATED_TOKEN)[0])


def _slots(wallet: str, tokens: Mapping[str, Token]) -> tuple[_Slot, ...]:
    return tuple(
        _Slot(symbol, token, program, ata_address(wallet, token.mint, program))
        for symbol, token in tokens.items()
        for program in TOKEN_PROGRAMS
    )


def _read(rpc: AccountsRpc, wallet: str, tokens: Mapping[str, Token]) -> tuple[int, dict[str, int]]:
    """(lamport native wallet, unit token di ATA per simbol) dari satu `getMultipleAccounts`."""
    slots = _slots(wallet, tokens)
    states = rpc.accounts([wallet, *(s.address for s in slots)])
    if len(states) != len(slots) + 1:
        raise VenueError("getMultipleAccounts returned the wrong number of accounts",
                         transient=False)  # fmt: skip
    native = states[0]
    units: dict[str, int] = dict.fromkeys(tokens, 0)
    for slot, state in zip(slots, states[1:], strict=True):
        units[slot.symbol] += _ata_units(slot, state, wallet)
    return (native.lamports if native is not None else 0), units


def read_balances(rpc: AccountsRpc, wallet: str, tokens: Mapping[str, Token]) -> dict[str, Balance]:
    """Saldo setiap token terdaftar; satu `getMultipleAccounts` (<= 100 alamat per panggilan)."""
    lamports, units = _read(rpc, wallet, tokens)
    result: dict[str, Balance] = {}
    for symbol, token in tokens.items():
        if token.mint == NATIVE_SOL_MINT:  # SOL native + wSOL di ATA (satu aset bagi TAOS)
            result[symbol] = Balance(symbol, from_units(lamports + units[symbol], SOL_DECIMALS))
        else:
            result[symbol] = Balance(symbol, from_units(units[symbol], token.decimals))
    return result


def outside_ata_warnings(
    rpc: OwnerTokensRpc, wallet: str, tokens: Mapping[str, Token]
) -> tuple[str, ...]:
    """Pengaman (review): satu `getTokenAccountsByOwner` per mint terdaftar. Bila total seluruh
    akun token milik wallet berbeda dari total ATA, kembalikan peringatan; selisihnya TIDAK
    dihitung sebagai saldo (dipakai saat startup dan di `taos dex swaps`, bukan tiap sinkron)."""
    _lamports, units = _read(rpc, wallet, tokens)
    warnings: list[str] = []
    for symbol, token in tokens.items():
        owned = sum(
            a.amount for a in rpc.token_balances(wallet, token.mint) if a.mint == token.mint
        )
        if owned != units[symbol]:
            held = from_units(owned, token.decimals)
            counted = from_units(units[symbol], token.decimals)
            warnings.append(
                f"{symbol}: the wallet's token accounts hold {held} but its ATA(s) hold"
                f" {counted}; the difference sits outside the ATA and is NOT counted by TAOS"
                " (move it to the ATA, or accept it as operator-owned)"
            )
    return tuple(warnings)


def _ata_units(slot: _Slot, state: AccountState | None, wallet: str) -> int:
    if state is None:
        return 0  # ATA belum dibuat: saldo 0
    token = state.token
    if (
        state.program != slot.program
        or token is None
        or token.mint != slot.token.mint
        or state.token_owner != wallet
        or token.decimals != slot.token.decimals
    ):
        raise VenueError(f"token account {slot.address} for {slot.symbol} does not match the"
                         " registry (program, mint, owner, or decimals)",
                         transient=False)  # fmt: skip
    return token.amount


__all__ = [
    "TOKEN_PROGRAMS",
    "AccountsRpc",
    "OwnerTokensRpc",
    "ata_address",
    "outside_ata_warnings",
    "read_balances",
]
