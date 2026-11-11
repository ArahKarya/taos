"""Payload Solana berbentuk nyata untuk test RPC/codec.

Bentuk direkam dari devnet (2026-11-11, apiVersion 4.4.0): getLatestBlockhash, getBlockHeight,
getSignatureStatuses (null dan finalized), getBalance, getTokenAccountsByOwner, dan getTransaction
jsonParsed (transfer SPL v0). Swap di bawah disusun dengan bentuk yang sama: OWNER menjual 0,5 SOL
ke USDC lewat Jupiter dengan akun WSOL sementara (dibuat dan ditutup di transaksi yang sama, jadi
tidak muncul di token balances) dan ATA USDC baru (sewa 2.039.280 lamport).
"""

import base64
from typing import cast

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


ATA = "OwnerUsdcAta11111111111111111111111111111111"
PAYER = "ThirdPartyPayer1111111111111111111111111111"
BLOCKHASH_BYTES = bytes(range(100, 132))


def create_account(source: str, new_account: str, lamports: int) -> Json:
    """Instruksi inner `system.createAccount` ter-parse (seperti dari program ATA)."""
    return {
        "parsed": {"info": {"lamports": lamports, "newAccount": new_account, "owner":
                            "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "source": source,
                            "space": 165}, "type": "createAccount"},
        "program": "system", "programId": "11111111111111111111111111111111", "stackHeight": 2,
    }  # fmt: skip


def close_account(account: str, destination: str) -> Json:
    return {
        "parsed": {"info": {"account": account, "destination": destination, "owner": OWNER},
                   "type": "closeAccount"},
        "program": "spl-token", "programId": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "stackHeight": None,
    }  # fmt: skip


def _tx(keys: list[Json], meta: Json, instructions: list[Json]) -> Json:
    return {
        "blockTime": 1794377477,
        "meta": meta,
        "slot": 521008446,
        "transaction": {
            "message": {"accountKeys": keys, "instructions": instructions,
                        "recentBlockhash": "x"},
            "signatures": [SIG],
        },
        "transactionIndex": 15,
        "version": 0,
    }  # fmt: skip


def _meta(pre: list[int], post: list[int], pre_tok: list[Json], post_tok: list[Json],
          inner: list[Json]) -> Json:  # fmt: skip
    return {
        "computeUnitsConsumed": 120000, "err": None, "fee": FEE,
        "innerInstructions": [{"index": 1, "instructions": inner}] if inner else [],
        "logMessages": [], "preBalances": pre, "postBalances": post, "preTokenBalances": pre_tok,
        "postTokenBalances": post_tok, "rewards": [], "status": {"Ok": None},
    }  # fmt: skip


def _keys(payer: str | None = None) -> list[Json]:
    keys = [
        _key(OWNER, signer=True),
        _key("TempWsoL1111111111111111111111111111111111"),  # WSOL sementara
        _key(ATA),  # ATA USDC owner
        _key("PoolWsolVau1t111111111111111111111111111111"),
        _key("PoolUsdcVau1t111111111111111111111111111111"),
        _key("JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"),
    ]
    return [_key(payer, signer=True), *keys] if payer else keys


def _swap_tokens() -> tuple[list[Json], list[Json]]:
    pre = [
        token_balance(3, WSOL, POOL, "100000000000", 9, 100.0),
        token_balance(4, USDC, POOL, "5000000000000", 6, 5000000.0),
    ]
    post = [
        token_balance(2, USDC, OWNER, "81234567", 6, 81.2),
        token_balance(3, WSOL, POOL, "100500000000", 9, 100.5),
        token_balance(4, USDC, POOL, "4999918765433", 6, 4999918.7),
    ]
    return pre, post


def swap_tx() -> Json:
    """OWNER (fee payer) menjual 0,5 SOL ke USDC dan membiayai sewa ATA USDC baru."""
    pre_tok, post_tok = _swap_tokens()
    pre = [2_000_000_000, 0, 0, 100_002_039_280, RENT, 1]
    post = [2_000_000_000 - 500_000_000 - FEE - RENT, 0, RENT, 100_502_039_280, RENT, 1]
    inner = [create_account(OWNER, ATA, RENT)]
    return _tx(_keys(), _meta(pre, post, pre_tok, post_tok, inner), [])


def third_party_swap_tx() -> Json:
    """Swap sama, tetapi PAYER (indeks 0) membayar fee DAN sewa ATA USDC milik OWNER."""
    pre_tok, post_tok = _swap_tokens()
    shift = [{**t, "accountIndex": cast("int", t["accountIndex"]) + 1} for t in pre_tok], [
        {**t, "accountIndex": cast("int", t["accountIndex"]) + 1} for t in post_tok]  # fmt: skip
    pre = [10_000_000, 2_000_000_000, 0, 0, 100_002_039_280, RENT, 1]
    post = [10_000_000 - FEE - RENT, 1_500_000_000, 0, RENT, 100_502_039_280, RENT, 1]
    inner = [create_account(PAYER, ATA, RENT)]
    return _tx(_keys(PAYER), _meta(pre, post, shift[0], shift[1], inner), [])


def reverse_swap_tx() -> Json:
    """OWNER menjual 81,234567 USDC dengan ATA yang sudah ada dan menerima 0,49 SOL (unwrap)."""
    pre = [1_000_000_000, 0, RENT, 100_502_039_280, RENT, 1]
    post = [1_000_000_000 + 490_000_000 - FEE, 0, RENT, 100_012_039_280, RENT, 1]
    pre_tok = [
        token_balance(2, USDC, OWNER, "81234567", 6, 81.2),
        token_balance(3, WSOL, POOL, "100500000000", 9, 100.5),
    ]
    post_tok = [
        token_balance(2, USDC, OWNER, "0", 6, None),
        token_balance(3, WSOL, POOL, "100010000000", 9, 100.0),
    ]
    return _tx(_keys(), _meta(pre, post, pre_tok, post_tok, []), [])


def reverse_swap_closing_ata_tx() -> Json:
    """Seperti `reverse_swap_tx`, lalu ATA USDC kosong ditutup dan sewanya kembali ke OWNER."""
    tx = reverse_swap_tx()
    meta = cast("Json", tx["meta"])
    meta["postBalances"] = [1_000_000_000 + 490_000_000 - FEE + RENT, 0, 0, 100_012_039_280,
                            RENT, 1]  # fmt: skip
    meta["postTokenBalances"] = [token_balance(3, WSOL, POOL, "100010000000", 9, 100.0)]
    message = cast("Json", cast("Json", tx["transaction"])["message"])
    message["instructions"] = [close_account(ATA, OWNER)]
    return tx


def failed_tx() -> Json:
    """Swap gagal (slippage) yang SEMPAT mencatat createAccount sebelum dibatalkan."""
    tx = swap_tx()
    meta = cast("Json", tx["meta"])
    meta["err"] = {"InstructionError": [3, {"Custom": 6001}]}
    meta["preTokenBalances"] = meta["postTokenBalances"] = []
    meta["postBalances"] = [2_000_000_000 - FEE, 0, 0, 100_002_039_280, RENT, 1]
    return tx


def message_bytes(*, versioned: bool, blockhash: bytes = BLOCKHASH_BYTES) -> bytes:
    """Pesan transaksi: [prefiks v0] header(3) + compact-u16 jumlah key + key + blockhash."""
    body = bytes([1, 0, 1]) + bytes([2]) + bytes(range(64)) + blockhash + b"\x01instr"
    return (b"\x80" + body) if versioned else body


def signed_tx_b64(signature: bytes = bytes(range(1, 65)), *, versioned: bool = True) -> str:
    """Transaksi: compact-u16 jumlah tanda tangan (1), 64 byte tanda tangan, pesan."""
    return base64.b64encode(bytes([1]) + signature + message_bytes(versioned=versioned)).decode()
