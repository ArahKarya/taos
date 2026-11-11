"""Kesetaraan pemotongan leg signer vs program Jupiter on-chain (review ulang M2), offline.

Bukti dari `tests/fixtures/jupiter_leg_split.json`: transaksi Jupiter nyata + varian rakitan yang
disimulasikan di mainnet (`simulateTransaction`, tanpa tanda tangan, tanpa kirim). Direkam ulang
dengan `uv run python -m tests.network.record_leg_split`; versi berjaringan:
`tests/network/test_jupiter_leg_split_sim.py`.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from taos.signer import jupiter
from tests.unit.signer import leg_split as ls

FIXTURE = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "jupiter_leg_split.json").read_text()
)
SWAPS: list[dict[str, Any]] = FIXTURE["swaps"]
CASES = [(swap, variant) for swap in SWAPS for variant in swap["variants"]]
CASE_IDS = [f"{swap['name']}-{variant['name']}" for swap, variant in CASES]

# Varian yang tata letak legnya tetap sah menurut aturan signer: diterima, dan simulasi harus
# menunjukkan CPI AMM dengan akun yang sama persis dengan leg signer (atau gagal atomik).
LAYOUT_PRESERVING = frozenset(
    {
        "terminator_in_fixed_writable",
        "terminator_in_fixed_readonly",
        "move_extra_to_next_leg",
        "drop_extra",
        "duplicate_extra",
    }
)
# Varian yang menggeser batas leg: wajib ditolak signer.
BOUNDARY_CHANGING = frozenset(ls.VARIANTS) - LAYOUT_PRESERVING
# Akun yang disebut AMM saat alamat Jupiter menggantikan akun tetap read-only (terminator_in_fixed).
REPLACED_SLOT = {"RaydiumClmm": "amm_config", "MeteoraDlmm": "bin_array_bitmap_extension"}


def test_pinned_tags_match_the_onchain_jupiter_idl() -> None:
    idl = FIXTURE["jupiter_idl"]
    assert idl["swap_variants"] == {
        str(tag): variant.name for tag, variant in jupiter.SWAP_VARIANTS.items()
    }
    assert idl["errors"]["6027"] == "IncorrectSwapProgramId"


def test_fixture_covers_every_variant_and_shared_multi_leg_routes() -> None:
    assert {variant["name"] for _, variant in CASES} == set(ls.VARIANTS)
    assert any(swap["shared"] and len(swap["route"]) > 1 for swap in SWAPS)
    assert {name for swap in SWAPS for name in swap["route"]} >= {
        "Whirlpool",
        "Raydium CLMM",
        "Meteora DLMM",
    }


@pytest.mark.parametrize("swap", SWAPS, ids=[swap["name"] for swap in SWAPS])
def test_baseline_accepted_and_simulated_with_the_signer_legs(swap: dict[str, Any]) -> None:
    simulation = swap["simulation"]

    assert ls.signer_decision(swap["tx"], swap["tables"], swap) == "accepted"
    assert simulation["err"] is None
    assert [call["accounts"] for call in simulation["amm_calls"]] == ls.leg_accounts(
        ls.resolve(swap["tx"], swap["tables"])
    )


@pytest.mark.parametrize(("swap", "variant"), CASES, ids=CASE_IDS)
def test_recorded_variant_is_reproducible_offline(
    swap: dict[str, Any], variant: dict[str, Any]
) -> None:
    view = ls.resolve(swap["tx"], swap["tables"])

    assert ls.craft(swap["tx"], view, variant["name"]) == variant["tx"]


@pytest.mark.parametrize(("swap", "variant"), CASES, ids=CASE_IDS)
def test_signer_decision_per_variant(swap: dict[str, Any], variant: dict[str, Any]) -> None:
    decision = ls.signer_decision(variant["tx"], swap["tables"], swap)

    if variant["name"] in BOUNDARY_CHANGING:
        assert decision.startswith("rejected: "), decision
    else:
        assert decision == "accepted"


@pytest.mark.parametrize(("swap", "variant"), CASES, ids=CASE_IDS)
def test_no_accepted_variant_runs_different_accounts_onchain(
    swap: dict[str, Any], variant: dict[str, Any]
) -> None:
    assert ls.equivalence_violations(swap, variant["tx"], variant["simulation"]) == []


@pytest.mark.parametrize(("swap", "variant"), CASES, ids=CASE_IDS)
def test_onchain_split_model_explains_every_simulation(
    swap: dict[str, Any], variant: dict[str, Any]
) -> None:
    assert ls.model_mismatches(swap, variant["tx"], variant["simulation"]) == []


def test_checker_flags_an_accepted_variant_with_different_cpi_accounts() -> None:
    # Pemeriksa sendiri harus bisa gagal: CPI rekaman digeser satu akun = pelanggaran M2.
    swap, variant = _variants("drop_extra")[0]
    calls = variant["simulation"]["amm_calls"]
    shifted = [{**calls[0], "accounts": calls[0]["accounts"][1:]}, *calls[1:]]
    tampered = {**variant["simulation"], "amm_calls": shifted}

    assert ls.equivalence_violations(swap, variant["tx"], tampered)
    assert ls.model_mismatches(swap, variant["tx"], tampered)
    assert ls.equivalence_violations(swap, variant["tx"], {"err": None, "amm_calls": calls[:-1]})


def _variants(name: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [(swap, variant) for swap, variant in CASES if variant["name"] == name]


def test_jupiter_inside_fixed_accounts_is_not_a_terminator_onchain() -> None:
    # Alamat Jupiter di posisi tetap read-only: Jupiter tetap meneruskan seluruh leg dan AMM
    # menolak akun itu sendiri (dengan nama slotnya), sama dengan pemotongan signer.
    for swap, variant in _variants("terminator_in_fixed_readonly"):
        first = ls.layout(ls.resolve(swap["tx"], swap["tables"])).legs[0].variant.name
        logs = "\n".join(variant["simulation"]["logs"])
        assert variant["simulation"]["err"] is not None
        if first in REPLACED_SLOT:
            assert f"caused by account: {REPLACED_SLOT[first]}" in logs


def test_early_terminator_ends_the_leg_onchain() -> None:
    # CPI menerima tepat akun tetap IDL tanpa tick/bin array: Jupiter memotong di alamat Jupiter
    # pertama setelah akun tetap, seperti signer.
    for swap, variant in _variants("early_terminator"):
        lay = ls.layout(ls.resolve(swap["tx"], swap["tables"]))
        leg = next(leg for leg in lay.legs if leg.variant.variable)
        first_call = variant["simulation"]["amm_calls"][0]["accounts"]
        assert len(first_call) == leg.variant.accounts - 1


def test_wrong_account_at_leg_program_position_fails_onchain() -> None:
    # Bukan program AMM di posisi program leg -> IncorrectSwapProgramId (6027) dari Jupiter.
    for swap, variant in _variants("shift_by_one"):
        assert variant["simulation"]["err"]["InstructionError"][1] == {"Custom": 6027}, swap["name"]
