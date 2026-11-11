"""Uji kesetaraan pemotongan leg Jupiter (review ulang M2): varian rakitan + tafsir simulasi.

Varian dirakit dari transaksi Jupiter nyata dengan mengubah **hanya daftar indeks akun** instruksi
Jupiter (kunci, ALT, dan data instruksi tetap), jadi signer dan program on-chain melihat akun yang
sama persis. Setiap varian diberi tahu posisi leg menurut signer (`split_legs` atas transaksi asli).
Varian yang tidak berlaku untuk suatu transaksi (mis. tanpa leg variabel) = `None`.
"""

import base64
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.instruction import CompiledInstruction
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction

from taos.config.signer_schema import SignerConfig, SignerMintConfig
from taos.signer import alt, jupiter
from taos.signer import programs as p
from taos.signer.jupiter_rules import Leg, split_legs
from taos.signer.policy import evaluate
from taos.signer.protocol import SignContext
from taos.signer.txview import PolicyViolation, TxView, decode_transaction
from tests.unit.signer import txbuild as tb

AMM_PROGRAMS = frozenset({str(p.WHIRLPOOL), str(p.RAYDIUM_CLMM), str(p.METEORA_DLMM)})


@dataclass(frozen=True)
class Layout:
    """Instruksi Jupiter di transaksi asli: indeks akun, leg signer, dan indeks kunci Jupiter."""

    indices: tuple[int, ...]
    legs: tuple[Leg, ...]
    jupiter_key: int


Edit = Callable[[Layout], tuple[int, ...] | None]


def recorded_tables(tables: Mapping[str, Mapping[str, str]]) -> tb.FakeTables:
    return tb.FakeTables(
        [
            AddressLookupTableAccount(
                Pubkey.from_string(address),
                list(alt.parse_table(entry["owner"], base64.b64decode(entry["data"]))),
            )
            for address, entry in tables.items()
        ]
    )


def resolve(tx: str, tables: Mapping[str, Mapping[str, str]]) -> TxView:
    return alt.resolve_lookup_tables(decode_transaction(tx), recorded_tables(tables))


def jupiter_position(view: TxView) -> int:
    programs = [view.program_id(ix) for ix in view.instructions]
    return programs.index(p.JUPITER_V6)


def layout(view: TxView) -> Layout:
    ix = view.instructions[jupiter_position(view)]
    route = jupiter.decode_route(bytes(ix.data))
    fixed = p.SHARED_FIXED_ACCOUNTS if route.shared else p.ROUTE_FIXED_ACCOUNTS
    legs = split_legs(view.accounts(ix), fixed, route.steps)
    return Layout(tuple(bytes(ix.accounts)), legs, ix.program_id_index)


def leg_accounts(view: TxView) -> list[list[str]]:
    """Akun tiap leg menurut signer, tanpa program AMM dan tanpa terminator Jupiter."""
    accounts = view.accounts(view.instructions[jupiter_position(view)])
    return [
        [str(key) for key in accounts[leg.start + 1 : leg.end - (1 if leg.variant.variable else 0)]]
        for leg in layout(view).legs
    ]


def with_jupiter_accounts(tx: str, indices: Sequence[int]) -> str:
    """Transaksi yang sama (tanpa tanda tangan) dengan daftar indeks akun Jupiter diganti."""
    original = VersionedTransaction.from_bytes(base64.b64decode(tx))
    message = original.message
    assert isinstance(message, MessageV0)
    position = jupiter_position(decode_transaction(tx))
    instructions = list(message.instructions)
    old = instructions[position]
    instructions[position] = CompiledInstruction(old.program_id_index, old.data, bytes(indices))
    crafted = MessageV0(
        message.header,
        list(message.account_keys),
        message.recent_blockhash,
        instructions,
        list(message.address_table_lookups),
    )
    signed = VersionedTransaction.populate(crafted, original.signatures)
    return base64.b64encode(bytes(signed)).decode()


def amm_calls(sim: Mapping[str, Any]) -> list[dict[str, object]]:
    """CPI ke program AMM (stack 2) dari jawaban `simulateTransaction` (jsonParsed)."""
    calls: list[dict[str, object]] = []
    for group in sim.get("innerInstructions") or []:
        for inner in group["instructions"]:
            if inner.get("programId") in AMM_PROGRAMS and inner.get("stackHeight") == 2:
                calls.append({"program": inner["programId"], "accounts": inner["accounts"]})
    return calls


# --- varian rakitan ---------------------------------------------------------------------------

# Posisi akun pool tetap yang tidak diperiksa signer, diganti alamat Jupiter untuk melihat apakah
# program on-chain memotong leg di sana. Writable: observationState CLMM, oracle DLMM (runtime
# menolak CPI karena alamat Jupiter read-only). Read-only: ammConfig CLMM, binArrayBitmapExtension
# DLMM, oracle Whirlpool, sehingga CPI ke AMM tetap terjadi dan daftar akunnya terlihat.
_UNCHECKED_WRITABLE = {"RaydiumClmm": 8, "MeteoraDlmm": 9}
_UNCHECKED_READONLY = {"RaydiumClmm": 2, "MeteoraDlmm": 2, "Whirlpool": 11}


def _extras(leg: Leg) -> int:
    return leg.end - leg.start - leg.variant.accounts - 1 if leg.variant.variable else 0


def _first(lay: Layout, wanted: Callable[[int, Leg], bool]) -> tuple[int, Leg] | None:
    return next(((i, leg) for i, leg in enumerate(lay.legs) if wanted(i, leg)), None)


def _insert(indices: tuple[int, ...], position: int, value: int) -> tuple[int, ...]:
    return (*indices[:position], value, *indices[position:])


def _remove(indices: tuple[int, ...], position: int) -> tuple[int, ...]:
    return (*indices[:position], *indices[position + 1 :])


def _swap(indices: tuple[int, ...], a: int, b: int) -> tuple[int, ...]:
    swapped = list(indices)
    swapped[a], swapped[b] = swapped[b], swapped[a]
    return tuple(swapped)


def _with_extras(lay: Layout) -> tuple[int, Leg] | None:
    return _first(lay, lambda _, leg: _extras(leg) > 0)


def early_terminator(lay: Layout) -> tuple[int, ...] | None:
    """(a) Alamat Jupiter disisipkan sebelum tick/bin array tambahan pertama."""
    found = _with_extras(lay)
    if found is None:
        return None
    leg = found[1]
    return _insert(lay.indices, leg.start + leg.variant.accounts, lay.jupiter_key)


def _replace_fixed(lay: Layout, offsets: Mapping[str, int]) -> tuple[int, ...] | None:
    found = _first(lay, lambda _, leg: leg.variant.name in offsets)
    if found is None:
        return None
    position = found[1].start + offsets[found[1].variant.name]
    return (*lay.indices[:position], lay.jupiter_key, *lay.indices[position + 1 :])


def terminator_in_fixed_writable(lay: Layout) -> tuple[int, ...] | None:
    """(a') Alamat Jupiter menggantikan akun pool tetap writable yang tidak diperiksa signer."""
    return _replace_fixed(lay, _UNCHECKED_WRITABLE)


def terminator_in_fixed_readonly(lay: Layout) -> tuple[int, ...] | None:
    """(a'') Alamat Jupiter menggantikan akun pool tetap read-only yang tidak diperiksa signer."""
    return _replace_fixed(lay, _UNCHECKED_READONLY)


def whirlpool_extra_account(lay: Layout) -> tuple[int, ...] | None:
    """(b) Satu akun tambahan (salinan akun pool leg) ditempel di belakang leg Whirlpool."""
    found = _first(lay, lambda _, leg: not leg.variant.variable)
    if found is None:
        return None
    leg = found[1]
    return _insert(lay.indices, leg.end, lay.indices[leg.start + 3])


def whirlpool_terminated(lay: Layout) -> tuple[int, ...] | None:
    """(b') Leg Whirlpool (tetap) diberi terminator Jupiter seperti leg variabel."""
    found = _first(lay, lambda _, leg: not leg.variant.variable)
    return None if found is None else _insert(lay.indices, found[1].end, lay.jupiter_key)


def shift_by_one(lay: Layout) -> tuple[int, ...] | None:
    """(c) Leg pertama bergeser satu: salinan akun ke-2 leg disisipkan sebelum program AMM."""
    leg = lay.legs[0]
    return _insert(lay.indices, leg.start, lay.indices[leg.start + 1])


def duplicate_terminator(lay: Layout) -> tuple[int, ...] | None:
    """(d) Terminator leg variabel pertama digandakan."""
    found = _first(lay, lambda _, leg: leg.variant.variable)
    return None if found is None else _insert(lay.indices, found[1].end, lay.jupiter_key)


def missing_terminator(lay: Layout) -> tuple[int, ...] | None:
    """(d') Terminator leg variabel pertama dihapus."""
    found = _first(lay, lambda _, leg: leg.variant.variable)
    return None if found is None else _remove(lay.indices, found[1].end - 1)


def boundary_earlier(lay: Layout) -> tuple[int, ...] | None:
    """(e) Terminator maju satu: array tambahan terakhir pindah ke awal leg berikutnya."""
    found = _first(lay, lambda i, leg: _extras(leg) > 0 and i + 1 < len(lay.legs))
    return None if found is None else _swap(lay.indices, found[1].end - 2, found[1].end - 1)


def boundary_later(lay: Layout) -> tuple[int, ...] | None:
    """(e') Terminator mundur satu: program AMM leg berikutnya masuk ke leg ini."""
    found = _first(lay, lambda i, leg: leg.variant.variable and i + 1 < len(lay.legs))
    return None if found is None else _swap(lay.indices, found[1].end - 1, found[1].end)


def move_extra_to_next_leg(lay: Layout) -> tuple[int, ...] | None:
    """(e'') Array tambahan terakhir pindah ke ekor leg variabel berikutnya (sebelum terminator)."""

    def wanted(i: int, leg: Leg) -> bool:
        return _extras(leg) > 0 and i + 1 < len(lay.legs) and lay.legs[i + 1].variant.variable

    found = _first(lay, wanted)
    if found is None:
        return None
    index, leg = found
    moved = lay.indices[leg.end - 2]
    return _insert(_remove(lay.indices, leg.end - 2), lay.legs[index + 1].end - 2, moved)


def drop_extra(lay: Layout) -> tuple[int, ...] | None:
    """Kontrol: satu array tambahan dibuang dari leg variabel (tata letak tetap sah)."""
    found = _with_extras(lay)
    return None if found is None else _remove(lay.indices, found[1].end - 2)


def duplicate_extra(lay: Layout) -> tuple[int, ...] | None:
    """Kontrol: array tambahan pertama digandakan sebelum terminator (tata letak tetap sah)."""
    found = _with_extras(lay)
    if found is None:
        return None
    leg = found[1]
    return _insert(lay.indices, leg.end - 1, lay.indices[leg.start + leg.variant.accounts])


VARIANTS: dict[str, Edit] = {
    "early_terminator": early_terminator,
    "terminator_in_fixed_writable": terminator_in_fixed_writable,
    "terminator_in_fixed_readonly": terminator_in_fixed_readonly,
    "whirlpool_extra_account": whirlpool_extra_account,
    "whirlpool_terminated": whirlpool_terminated,
    "shift_by_one": shift_by_one,
    "duplicate_terminator": duplicate_terminator,
    "missing_terminator": missing_terminator,
    "boundary_earlier": boundary_earlier,
    "boundary_later": boundary_later,
    "move_extra_to_next_leg": move_extra_to_next_leg,
    "drop_extra": drop_extra,
    "duplicate_extra": duplicate_extra,
}


class _NoUsage:
    def signed_amount(self, mint: str) -> Decimal:
        return Decimal(0)

    def fee_lamports(self) -> int:
        return 0


def _config(input_mint: str, output_mint: str) -> SignerConfig:
    mints = {
        mint: SignerMintConfig(
            mint=mint, decimals=0, max_in_per_tx=Decimal(10**20), max_in_per_day=Decimal(10**20)
        )
        for mint in (input_mint, output_mint)
    }
    return tb.signer_config(mints=mints, max_compute_unit_price_micro_lamports=10_000_000)


def signer_decision(
    tx: str, tables: Mapping[str, Mapping[str, str]], swap: Mapping[str, str]
) -> str:
    """ "accepted" atau alasan penolakan kebijakan signer, offline dengan ALT rekaman."""
    context = SignContext(
        "swap",
        swap["input_mint"],
        swap["output_mint"],
        int(swap["in_amount"]),
        int(swap["min_out"]),
    )
    config = _config(swap["input_mint"], swap["output_mint"])
    wallet = Pubkey.from_string(swap["wallet"])
    try:
        evaluate(resolve(tx, tables), context, wallet, config, _NoUsage())
    except PolicyViolation as exc:
        return f"rejected: {exc}"
    return "accepted"


def craft(tx: str, view: TxView, name: str) -> str | None:
    indices = VARIANTS[name](layout(view))
    return None if indices is None else with_jupiter_accounts(tx, indices)


# --- model pemotongan on-chain yang teramati & pemeriksa kesetaraan -----------------------------


def onchain_legs(view: TxView) -> list[list[str]]:
    """Pemotongan yang teramati di simulasi: leg tetap = jumlah akun IDL; leg variabel berakhir di
    alamat Jupiter pertama **setelah** akun tetap, atau di akhir daftar bila tidak ada. Akun CPI =
    leg tanpa akun program (posisi 0) dan tanpa terminator. Tanpa pemeriksaan program/habis-tepat:
    model ini meramalkan apa yang dikirim Jupiter ke AMM, bukan apa yang diterima signer."""
    ix = view.instructions[jupiter_position(view)]
    route = jupiter.decode_route(bytes(ix.data))
    accounts = [str(key) for key in view.accounts(ix)]
    start = p.SHARED_FIXED_ACCOUNTS if route.shared else p.ROUTE_FIXED_ACCOUNTS
    legs: list[list[str]] = []
    for step in route.steps:
        variant = jupiter.SWAP_VARIANTS[step.variant]
        end = start + variant.accounts
        if not variant.variable:
            legs.append(accounts[start + 1 : end])
            start = end
            continue
        tail = accounts[end:]
        stop = end + tail.index(str(p.JUPITER_V6)) if str(p.JUPITER_V6) in tail else len(accounts)
        legs.append(accounts[start + 1 : stop])
        start = stop + 1
    return legs


def _calls(simulation: Mapping[str, Any]) -> list[list[str]]:
    return [list(call["accounts"]) for call in simulation["amm_calls"]]


def model_mismatches(swap: Mapping[str, Any], tx: str, simulation: Mapping[str, Any]) -> list[str]:
    """CPI AMM teramati = awalan ramalan `onchain_legs` (leg ke-n = CPI ke-n)."""
    predicted = onchain_legs(resolve(tx, swap["tables"]))
    observed = _calls(simulation)
    if len(observed) > len(predicted) or observed != predicted[: len(observed)]:
        return [f"{swap['name']}: AMM calls differ from the on-chain split model"]
    return []


def equivalence_violations(
    swap: Mapping[str, Any], tx: str, simulation: Mapping[str, Any]
) -> list[str]:
    """Pelanggaran M2: varian yang **diterima signer** tetapi CPI AMM-nya memakai akun yang berbeda
    dari leg signer (atau sukses tanpa menjalankan semua leg signer)."""
    tables = swap["tables"]
    if signer_decision(tx, tables, swap) != "accepted":
        return []
    expected = leg_accounts(resolve(tx, tables))
    observed = _calls(simulation)
    if observed != expected[: len(observed)]:
        return [f"{swap['name']}: accepted transaction ran AMM CPIs with different accounts"]
    if simulation["err"] is None and len(observed) != len(expected):
        return [f"{swap['name']}: accepted transaction succeeded without running every leg"]
    return []
