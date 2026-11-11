"""Klien baca-saja untuk uji M2: quote/swap-build Jupiter publik + RPC mainnet publik.

Hanya `getAccountInfo` (ALT) dan `simulateTransaction` (`sigVerify: false`,
`replaceRecentBlockhash: true`); tidak ada `sendTransaction`, tidak ada kunci privat. Transaksi
dibangun untuk alamat publik wallet yang sudah memegang SOL, jadi tidak butuh dana operator.
"""

import base64
import json
import time
import zlib
from collections.abc import Mapping
from typing import Any

import httpx
from solders.pubkey import Pubkey

from taos.signer import programs as p
from taos.signer.txview import decode_transaction

RPC_URL = "https://api.mainnet-beta.solana.com"
JUPITER_URL = "https://lite-api.jup.ag/swap/v1"
# Hot wallet bursa (alamat publik, ~9 juta SOL, akun System) yang dipakai sebagai fee payer dan
# pemilik token input simulasi. Tidak ada kunci; transaksi tidak pernah ditandatangani.
PUBLIC_WALLET = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"
_JUPITER_GAP_S = 2.2  # lite-api ~5 permintaan / 10 detik
_RPC_GAP_S = 0.6
SIMULATE_CONFIG: Mapping[str, object] = {
    "encoding": "base64",
    "sigVerify": False,
    "replaceRecentBlockhash": True,
    "innerInstructions": True,
    "commitment": "confirmed",
}


class ReadOnlyClient:
    def __init__(self, timeout_s: float = 30.0) -> None:
        self._http = httpx.Client(timeout=timeout_s, trust_env=False)

    def close(self) -> None:
        self._http.close()

    def _rpc(self, method: str, params: list[Any]) -> Any:
        assert method in {"getAccountInfo", "simulateTransaction"}, method
        time.sleep(_RPC_GAP_S)
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        reply = self._http.post(RPC_URL, json=body).raise_for_status().json()
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error']}")
        return reply["result"]

    def quote(self, input_mint: str, output_mint: str, amount: int, dexes: str) -> Any:
        time.sleep(_JUPITER_GAP_S)
        params: dict[str, str | int] = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": amount,
            "slippageBps": 50,
            "dexes": dexes,
        }
        return self._http.get(f"{JUPITER_URL}/quote", params=params).raise_for_status().json()

    def swap(self, quote: Any) -> str:
        time.sleep(_JUPITER_GAP_S)
        body = {"quoteResponse": quote, "userPublicKey": PUBLIC_WALLET}
        reply = self._http.post(f"{JUPITER_URL}/swap", json=body).raise_for_status().json()
        return str(reply["swapTransaction"])

    def tables(self, tx: str) -> dict[str, dict[str, str]]:
        """Isi ALT transaksi, format sama dengan `tests/fixtures/jupiter_alts.json`."""
        view = decode_transaction(tx)
        lookups = getattr(view.message, "address_table_lookups", [])
        found: dict[str, dict[str, str]] = {}
        for lookup in lookups:
            address = str(lookup.account_key)
            value = self._rpc("getAccountInfo", [address, {"encoding": "base64"}])["value"]
            found[address] = {"owner": value["owner"], "data": value["data"][0]}
        return found

    def jupiter_idl(self) -> dict[str, Any]:
        """IDL Anchor yang dipublikasikan on-chain oleh program Jupiter v6 (akun `anchor:idl`)."""
        base = Pubkey.find_program_address([], p.JUPITER_V6)[0]
        address = Pubkey.create_with_seed(base, "anchor:idl", p.JUPITER_V6)
        value = self._rpc("getAccountInfo", [str(address), {"encoding": "base64"}])["value"]
        raw = base64.b64decode(value["data"][0])
        # 8 diskriminator + 32 authority + u32 panjang, lalu JSON terkompresi zlib.
        size = int.from_bytes(raw[40:44], "little")
        idl = json.loads(zlib.decompress(raw[44 : 44 + size]))
        variants = next(t for t in idl["types"] if t["name"] == "Swap")["type"]["variants"]
        return {
            "address": str(address),
            "owner": value["owner"],
            "swap_variant_count": len(variants),
            "swap_variants": {str(tag): variants[tag]["name"] for tag in (17, 26, 38)},
            "errors": {str(e["code"]): e["name"] for e in idl["errors"]},
        }

    def simulate(self, tx: str) -> dict[str, Any]:
        base64.b64decode(tx, validate=True)
        params = [tx, dict(SIMULATE_CONFIG)]
        return self._rpc("simulateTransaction", params)["value"]
