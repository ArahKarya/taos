"""Rekam ulang fixture uji M2 (baca-saja, mainnet publik, tanpa kunci, tanpa dana).

    uv run python -m tests.network.record_leg_split

Untuk tiap rute dasar: quote + swap-build Jupiter untuk `PUBLIC_WALLET`, isi ALT, simulasi
transaksi asli, lalu simulasi setiap varian rakitan (`tests/unit/signer/leg_split.py`). Hasil ke
`tests/fixtures/jupiter_leg_split.json`.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from taos.signer import jupiter
from taos.signer.txview import PolicyViolation, decode_transaction
from tests.network.jupiter_sim import PUBLIC_WALLET, RPC_URL, ReadOnlyClient
from tests.unit.signer import leg_split as ls

FIXTURE = Path(__file__).parents[1] / "fixtures" / "jupiter_leg_split.json"
SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
JITOSOL = "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn"

# (nama, filter `dexes`, mint input, mint output, jumlah input dalam unit terkecil)
BASELINES: tuple[tuple[str, str, str, str, int], ...] = (
    ("whirlpool", "Whirlpool", SOL, USDC, 100_000_000),
    ("raydium_clmm", "Raydium CLMM", SOL, USDC, 100_000_000),
    ("meteora_dlmm", "Meteora DLMM", SOL, USDC, 100_000_000),
    ("split_whirlpool_dlmm", "Meteora DLMM,Whirlpool", SOL, USDC, 20_000_000_000_000),
    ("split_clmm_dlmm", "Raydium CLMM,Meteora DLMM", SOL, USDC, 3_000_000_000_000),
    # USDC -> JitoSOL: Jupiter biasanya memilih multi-hop shared_accounts_route.
    ("usdc_jitosol_whirlpool_clmm", "Whirlpool,Raydium CLMM", USDC, JITOSOL, 100_000_000),
    ("usdc_jitosol_whirlpool_dlmm", "Whirlpool,Meteora DLMM", USDC, JITOSOL, 100_000_000),
)


def simulation(client: ReadOnlyClient, tx: str) -> dict[str, Any]:
    value = client.simulate(tx)
    return {
        "err": value.get("err"),
        "units": value.get("unitsConsumed"),
        "logs": value.get("logs") or [],
        "amm_calls": ls.amm_calls(value),
    }


_ATTEMPTS = 3


def _pinned_swap(client: ReadOnlyClient, spec: tuple[str, str, str, str, int]) -> tuple[Any, str]:
    """Quote + swap yang semua langkahnya varian terpin (Jupiter kadang memilih varian lain)."""
    _, dexes, input_mint, output_mint, amount = spec
    for _ in range(_ATTEMPTS):
        quote = client.quote(input_mint, output_mint, amount, dexes)
        tx = client.swap(quote)
        try:
            view = decode_transaction(tx)
            jupiter.decode_route(bytes(view.instructions[ls.jupiter_position(view)].data))
        except PolicyViolation as exc:
            print(f"{spec[0]}: {exc}; retrying")
            continue
        return quote, tx
    raise RuntimeError(f"{spec[0]}: no route with pinned variants after {_ATTEMPTS} attempts")


def baseline(client: ReadOnlyClient, spec: tuple[str, str, str, str, int]) -> dict[str, Any]:
    name, dexes, input_mint, output_mint, _ = spec
    quote, tx = _pinned_swap(client, spec)
    view = decode_transaction(tx)
    route = jupiter.decode_route(bytes(view.instructions[ls.jupiter_position(view)].data))
    return {
        "name": name,
        "dexes": dexes,
        "shared": route.shared,
        "route": [step["swapInfo"]["label"] for step in quote["routePlan"]],
        "wallet": PUBLIC_WALLET,
        "input_mint": input_mint,
        "output_mint": output_mint,
        "in_amount": quote["inAmount"],
        "quoted_out": quote["outAmount"],
        "min_out": quote["otherAmountThreshold"],
        "slippage_bps": str(quote["slippageBps"]),
        "tx": tx,
        "tables": client.tables(tx),
        "simulation": simulation(client, tx),
    }


def variants(client: ReadOnlyClient, swap: dict[str, Any]) -> list[dict[str, Any]]:
    view = ls.resolve(swap["tx"], swap["tables"])
    recorded: list[dict[str, Any]] = []
    for name in ls.VARIANTS:
        tx = ls.craft(swap["tx"], view, name)
        if tx is None:
            continue
        recorded.append({"name": name, "tx": tx, "simulation": simulation(client, tx)})
    return recorded


def record() -> dict[str, Any]:
    client = ReadOnlyClient()
    try:
        idl = client.jupiter_idl()
        swaps = [baseline(client, spec) for spec in BASELINES]
        for swap in swaps:
            swap["variants"] = variants(client, swap)
    finally:
        client.close()
    return {
        "_comment": (
            "M2 leg-split equivalence evidence. Jupiter lite-api quote/swap built for the PUBLIC "
            "address in `wallet` (no key, never signed or sent); mainnet simulateTransaction with "
            "sigVerify=false, replaceRecentBlockhash=true, innerInstructions=true. Variants only "
            "edit the Jupiter instruction's account index list (tests/unit/signer/leg_split.py)."
        ),
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "rpc": RPC_URL,
        "jupiter_idl": idl,
        "swaps": swaps,
    }


def main() -> None:
    FIXTURE.write_text(json.dumps(record(), indent=1) + "\n")


if __name__ == "__main__":
    main()
