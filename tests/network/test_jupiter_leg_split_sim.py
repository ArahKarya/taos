"""M2: ulangi simulasi kesetaraan pemotongan leg terhadap program Jupiter mainnet SUNGGUHAN.

Dilewati secara default (`-m "not network"`). Menjalankan (baca-saja, tanpa kunci, tanpa dana;
hanya quote/swap-build Jupiter lite-api dan `getAccountInfo`/`simulateTransaction` RPC publik):

    uv run pytest -m network tests/network/test_jupiter_leg_split_sim.py

Butuh beberapa menit karena batas laju lite-api dan RPC publik. Untuk memperbarui fixture offline
gunakan `uv run python -m tests.network.record_leg_split`.
"""

from typing import Any

import pytest

from tests.network import record_leg_split as rec
from tests.unit.signer import leg_split as ls

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def fresh() -> dict[str, Any]:
    return rec.record()


def test_pinned_tags_still_match_the_onchain_idl(fresh: dict[str, Any]) -> None:
    assert fresh["jupiter_idl"]["swap_variants"] == {
        "17": "Whirlpool",
        "26": "RaydiumClmm",
        "38": "MeteoraDlmm",
    }


def test_fresh_baselines_simulate_with_the_signer_legs(fresh: dict[str, Any]) -> None:
    for swap in fresh["swaps"]:
        assert ls.signer_decision(swap["tx"], swap["tables"], swap) == "accepted", swap["name"]
        assert swap["simulation"]["err"] is None, swap["name"]
        assert [call["accounts"] for call in swap["simulation"]["amm_calls"]] == ls.leg_accounts(
            ls.resolve(swap["tx"], swap["tables"])
        ), swap["name"]


def test_fresh_variants_keep_signer_and_onchain_split_equal(fresh: dict[str, Any]) -> None:
    problems = [
        f"{variant['name']}: {problem}"
        for swap in fresh["swaps"]
        for variant in swap["variants"]
        for problem in (
            ls.equivalence_violations(swap, variant["tx"], variant["simulation"])
            + ls.model_mismatches(swap, variant["tx"], variant["simulation"])
        )
    ]

    assert problems == []
