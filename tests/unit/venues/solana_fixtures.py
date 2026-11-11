"""Payload Solana berbentuk nyata untuk test RPC/codec.

Bentuk direkam dari devnet (2026-11-11, apiVersion 4.4.0): getLatestBlockhash, getBlockHeight,
getSignatureStatuses (null dan finalized), getBalance, getTokenAccountsByOwner, dan getTransaction
jsonParsed (transfer SPL v0). Swap di bawah disusun dengan bentuk yang sama: OWNER menjual 0,5 SOL
ke USDC lewat Jupiter dengan akun WSOL sementara (dibuat dan ditutup di transaksi yang sama, jadi
tidak muncul di token balances) dan ATA USDC baru (sewa 2.039.280 lamport).
"""

import base64
import copy

OWNER = "BS5QyQcsFbrep8mNrCh5DtnTaihB2C2HUZEW8UJbY2xM"
POOL = "HS8qau2Mbg6pGDmGuYrz7dmmCE7mUXLCgjDve5p8UvTJ"
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SIG = "24HgYNN24xDEnQqxQJ7XWfv6MkaLwKy8PMzto8FW8vA9C8PcmVGRomBnugkbcrbVGNUW4uFyY2vyCgbgUfzEDTEW"
FEE = 12155
RENT = 2_039_280

Json = dict[str, object]


def rpc_ok(result: object, *, slot: int = 521008380) -> Json:
    return {"jsonrpc": "2.0", "result": result, "id": 1}


def ctx(value: object, *, slot: int = 521008380) -> Json:
    return {"context": {"apiVersion": "4.4.0", "slot": slot}, "value": value}


def rpc_error(code: int, message: str, data: object = None) -> Json:
    error: Json = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "error": error, "id": 1}


def token_balance(  # noqa: PLR0913, PLR0917 - satu argumen per field RPC
    index: int, mint: str, owner: str, amount: str, decimals: int, ui: object
) -> Json:
    return {
        "accountIndex": index,
        "mint": mint,
        "owner": owner,
        "programId": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        # uiAmount sengaja tidak konsisten dengan amount: kode yang memakainya akan ketahuan.
        "uiTokenAmount": {"amount": amount, "decimals": decimals, "uiAmount": ui,
                          "uiAmountString": "garbage"},
    }  # fmt: skip


def _key(pubkey: str, *, signer: bool = False) -> Json:
    return {"pubkey": pubkey, "signer": signer, "source": "transaction", "writable": True}


def swap_tx() -> Json:
    keys = [
        _key(OWNER, signer=True),
        _key("TempWsoL1111111111111111111111111111111111"),  # WSOL sementara
        _key("OwnerUsdcAta11111111111111111111111111111111"),  # ATA USDC baru
        _key("PoolWsolVau1t111111111111111111111111111111"),
        _key("PoolUsdcVau1t111111111111111111111111111111"),
        _key("JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"),
    ]
    pre_balances = [2_000_000_000, 0, 0, 100_002_039_280, RENT, 1]
    post_balances = [2_000_000_000 - 500_000_000 - FEE - RENT, 0, RENT, 100_502_039_280, RENT, 1]
    pre_tokens = [
        token_balance(3, WSOL, POOL, "100000000000", 9, 100.0),
        token_balance(4, USDC, POOL, "5000000000000", 6, 5000000.0),
    ]
    post_tokens = [
        token_balance(2, USDC, OWNER, "81234567", 6, 81.2),
        token_balance(3, WSOL, POOL, "100500000000", 9, 100.5),
        token_balance(4, USDC, POOL, "4999918765433", 6, 4999918.7),
    ]
    meta: Json = {
        "computeUnitsConsumed": 120000, "err": None, "fee": FEE, "innerInstructions": [],
        "logMessages": [], "preBalances": pre_balances, "postBalances": post_balances,
        "preTokenBalances": pre_tokens, "postTokenBalances": post_tokens, "rewards": [],
        "status": {"Ok": None},
    }  # fmt: skip
    return {
        "blockTime": 1794377477,
        "meta": meta,
        "slot": 521008446,
        "transaction": {
            "message": {"accountKeys": keys, "instructions": [], "recentBlockhash": "x"},
            "signatures": [SIG],
        },
        "transactionIndex": 15,
        "version": 0,
    }


def reverse_swap_tx() -> Json:
    """OWNER menjual 81,234567 USDC dengan ATA yang sudah ada dan menerima 0,49 SOL (unwrap)."""
    tx = copy.deepcopy(swap_tx())
    meta = tx["meta"]
    assert isinstance(meta, dict)
    meta["preBalances"] = [1_000_000_000, 0, RENT, 100_502_039_280, RENT, 1]
    meta["postBalances"] = [1_000_000_000 + 490_000_000 - FEE, 0, RENT, 100_012_039_280, RENT, 1]
    meta["preTokenBalances"] = [
        token_balance(2, USDC, OWNER, "81234567", 6, 81.2),
        token_balance(3, WSOL, POOL, "100500000000", 9, 100.5),
    ]
    meta["postTokenBalances"] = [
        token_balance(2, USDC, OWNER, "0", 6, None),
        token_balance(3, WSOL, POOL, "100010000000", 9, 100.0),
    ]
    return tx


def signed_tx_b64(signature: bytes = bytes(range(1, 65))) -> str:
    """Transaksi minimal: compact-u16 jumlah tanda tangan (1), 64 byte tanda tangan, pesan."""
    return base64.b64encode(bytes([1]) + signature + b"\x80message").decode()
