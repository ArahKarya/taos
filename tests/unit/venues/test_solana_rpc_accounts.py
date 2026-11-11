"""`getMultipleAccounts` (saldo wallet dalam satu panggilan) dan `getSlot` (cek finalized)."""

import json
from collections.abc import Callable

import httpx
import pytest

from taos.venues.solana_codec import AccountState, SolanaRpcError, TokenAccount
from taos.venues.solana_rpc import MAX_ACCOUNTS_PER_CALL, SolanaRpc
from tests.unit.venues.solana_fixtures import OWNER, POOL, USDC, ctx, rpc_ok

URL = "https://rpc.test"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
SYSTEM_PROGRAM = "11111111111111111111111111111111"
ATA = "58p6Uutkh3N16y9m5jKsjNqq4bMjM4MKj3aVyPyER9if"
Handler = Callable[[dict[str, object]], httpx.Response]


def _rpc(handler: Handler) -> tuple[SolanaRpc, list[dict[str, object]]]:
    seen: list[dict[str, object]] = []

    def transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return handler(body)

    client = httpx.Client(transport=httpx.MockTransport(transport))
    return SolanaRpc(URL, client=client, sleep=lambda _d: None), seen


def _const(payload: object) -> Handler:
    return lambda _body: httpx.Response(200, content=json.dumps(payload).encode())


def token_account(mint: str = USDC, owner: str = OWNER, amount: str = "229346657") -> object:
    return {
        "data": {"parsed": {"info": {
            "isNative": False, "mint": mint, "owner": owner, "state": "initialized",
            "tokenAmount": {"amount": amount, "decimals": 6, "uiAmount": 229.346657,
                            "uiAmountString": "229.346657"},
        }, "type": "account"}, "program": "spl-token", "space": 165},
        "executable": False, "lamports": 2039280, "owner": TOKEN_PROGRAM,
        "rentEpoch": 18446744073709551615, "space": 165,
    }  # fmt: skip


def system_account(lamports: int = 1510287951430) -> object:
    return {"data": ["", "base64"], "executable": False, "lamports": lamports,
            "owner": SYSTEM_PROGRAM, "rentEpoch": 18446744073709551615,
            "space": 0}  # fmt: skip


def test_accounts_reads_wallet_lamports_and_token_accounts_in_one_call() -> None:
    value = [system_account(), token_account(), None]
    rpc, seen = _rpc(_const(rpc_ok(ctx(value))))

    wallet, ata, missing = rpc.accounts([OWNER, ATA, POOL])

    assert len(seen) == 1
    assert seen[0]["method"] == "getMultipleAccounts"
    assert seen[0]["params"] == [[OWNER, ATA, POOL],
                                 {"encoding": "jsonParsed", "commitment": "confirmed"}]  # fmt: skip
    assert wallet == AccountState(OWNER, 1510287951430, SYSTEM_PROGRAM, None, None)
    assert ata == AccountState(ATA, 2039280, TOKEN_PROGRAM,
                               TokenAccount(ATA, USDC, 229346657, 6), OWNER)  # fmt: skip
    assert missing is None


def test_accounts_are_chunked_at_the_rpc_limit() -> None:
    keys = [f"k{i}" for i in range(MAX_ACCOUNTS_PER_CALL + 1)]

    def handler(body: dict[str, object]) -> httpx.Response:
        params = body["params"]
        assert isinstance(params, list)
        count = len(params[0])  # pyright: ignore[reportUnknownArgumentType]
        return httpx.Response(200, content=json.dumps(rpc_ok(ctx([None] * count))).encode())

    rpc, seen = _rpc(handler)

    assert rpc.accounts(keys) == (None,) * len(keys)
    assert len(seen) == 2


@pytest.mark.parametrize(
    "value",
    [
        {"not": "a list"},
        [None, None],  # jumlah entri tidak sama dengan jumlah alamat
        [{"lamports": 1.5, "owner": SYSTEM_PROGRAM, "data": ["", "base64"]}],
        [
            {
                "lamports": 1,
                "owner": TOKEN_PROGRAM,
                "data": {"program": "spl-token", "parsed": {"type": "account"}},
            }
        ],
    ],
)
def test_malformed_accounts_are_rejected(value: object) -> None:
    rpc, _ = _rpc(_const(rpc_ok(ctx(value))))

    with pytest.raises(SolanaRpcError) as info:
        rpc.accounts([OWNER])
    assert info.value.transient is False


def test_token_amount_float_is_never_read() -> None:
    bad = token_account(amount="1.5")
    rpc, _ = _rpc(_const(rpc_ok(ctx([bad]))))

    with pytest.raises(SolanaRpcError):
        rpc.accounts([ATA])


def test_slot_with_commitment() -> None:
    rpc, seen = _rpc(_const(rpc_ok(521008380)))

    assert rpc.slot("finalized") == 521008380
    assert seen[0]["method"] == "getSlot"
    assert seen[0]["params"] == [{"commitment": "finalized"}]
