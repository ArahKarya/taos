"""Klien JSON-RPC Solana (#134) lewat httpx.MockTransport dengan payload berbentuk devnet."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from taos.venues.solana_codec import (
    SendRejectedError,
    SendUncertainError,
    SolanaRpcError,
    TokenAccount,
    signature_of,
)
from taos.venues.solana_rpc import (
    Blockhash,
    Commitment,
    Confirmation,
    ConfirmationKind,
    SignatureStatus,
    SolanaRpc,
    await_confirmation,
)
from tests.unit.venues.solana_fixtures import (
    OWNER,
    POOL,
    SIG,
    USDC,
    ctx,
    rpc_error,
    rpc_ok,
    signed_tx_b64,
    swap_tx,
)

URL = "https://rpc.test"
T0 = datetime(2026, 11, 11, tzinfo=UTC)

Handler = Callable[[dict[str, object]], httpx.Response]


class Clock:
    def __init__(self) -> None:
        self.now = T0
        self.slept: list[timedelta] = []

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, delay: timedelta) -> None:
        self.slept.append(delay)
        self.now += delay


def _rpc(handler: Handler, clock: Clock | None = None) -> tuple[SolanaRpc, list[dict[str, object]]]:
    seen: list[dict[str, object]] = []
    clk = clock or Clock()

    def transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return handler(body)

    client = httpx.Client(transport=httpx.MockTransport(transport))
    return SolanaRpc(URL, client=client, clock=clk, sleep=clk.sleep), seen


def _json(payload: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(payload).encode())


def _const(payload: object, status: int = 200) -> Handler:
    return lambda _body: _json(payload, status)


# --- baca ----------------------------------------------------------------------------------------


def test_latest_blockhash_devnet_shape() -> None:
    value = {"blockhash": "CXNaZxdyQQaVJjkA5FqY3YGNWqjMnLbdMokUjPSSwZZ1",
             "lastValidBlockHeight": 508144336}  # fmt: skip
    rpc, seen = _rpc(_const(rpc_ok(ctx(value))))

    assert rpc.latest_blockhash() == Blockhash(
        "CXNaZxdyQQaVJjkA5FqY3YGNWqjMnLbdMokUjPSSwZZ1", 508144336
    )
    assert seen[0]["method"] == "getLatestBlockhash"
    assert seen[0]["params"] == [{"commitment": "confirmed"}]


def test_block_height_with_commitment() -> None:
    rpc, seen = _rpc(_const(rpc_ok(508144186)))

    assert rpc.block_height("finalized") == 508144186
    assert seen[0]["params"] == [{"commitment": "finalized"}]


def test_balance_is_integer_lamports() -> None:
    rpc, seen = _rpc(_const(rpc_ok(ctx(1510287951430))))

    assert rpc.balance(OWNER) == 1510287951430
    assert seen[0]["params"] == [OWNER, {"commitment": "confirmed"}]


def test_token_balances_devnet_shape() -> None:
    account = {
        "account": {
            "data": {"parsed": {"info": {
                "isNative": False, "mint": USDC, "owner": POOL, "state": "initialized",
                "tokenAmount": {"amount": "229346657", "decimals": 6, "uiAmount": 1.0,
                                "uiAmountString": "1"},
            }, "type": "account"}, "program": "spl-token", "space": 165},
            "executable": False, "lamports": 1488440,
            "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "space": 165,
        },
        "pubkey": "58p6Uutkh3N16y9m5jKsjNqq4bMjM4MKj3aVyPyER9if",
    }  # fmt: skip
    rpc, seen = _rpc(_const(rpc_ok(ctx([account]))))

    accounts = rpc.token_balances(POOL, USDC)

    assert accounts == (
        TokenAccount("58p6Uutkh3N16y9m5jKsjNqq4bMjM4MKj3aVyPyER9if", USDC, 229346657, 6),
    )
    assert accounts[0].value == Decimal("229.346657")
    assert seen[0]["params"] == [POOL, {"mint": USDC},
                                 {"encoding": "jsonParsed", "commitment": "confirmed"}]  # fmt: skip


def test_token_balances_empty() -> None:
    rpc, _ = _rpc(_const(rpc_ok(ctx([]))))

    assert rpc.token_balances(OWNER, USDC) == ()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([None], None),
        ([{"confirmationStatus": "finalized", "confirmations": None, "err": None,
           "slot": 521008453, "status": {"Ok": None}}],
         SignatureStatus(521008453, "finalized", None)),
        ([{"confirmationStatus": "processed", "confirmations": 0, "err": None, "slot": 7,
           "status": {"Ok": None}}],
         SignatureStatus(7, "processed", None)),
        ([{"confirmationStatus": "confirmed", "confirmations": 3,
           "err": {"InstructionError": [3, {"Custom": 6001}]}, "slot": 9,
           "status": {"Err": {"InstructionError": [3, {"Custom": 6001}]}}}],
         SignatureStatus(9, "confirmed", '{"InstructionError": [3, {"Custom": 6001}]}')),
    ],
)  # fmt: skip
def test_signature_status_shapes(value: object, expected: SignatureStatus | None) -> None:
    rpc, seen = _rpc(_const(rpc_ok(ctx(value))))

    assert rpc.signature_status(SIG) == expected
    assert seen[0]["params"] == [[SIG], {"searchTransactionHistory": True}]


def test_signature_status_reached() -> None:
    status = SignatureStatus(1, "confirmed", None)

    assert status.reached("processed")
    assert status.reached("confirmed")
    assert not status.reached("finalized")
    assert not SignatureStatus(1, None, None).reached("processed")


def test_get_transaction_params_and_decimal_parsing() -> None:
    rpc, seen = _rpc(_const(rpc_ok(swap_tx())))

    tx = rpc.get_transaction(SIG)

    assert seen[0]["params"] == [SIG, {"encoding": "jsonParsed", "commitment": "confirmed",
                                       "maxSupportedTransactionVersion": 0}]  # fmt: skip
    assert tx is not None
    meta = tx["meta"]
    assert isinstance(meta, dict)
    ui = meta["postTokenBalances"][0]["uiTokenAmount"]  # type: ignore[index]
    assert isinstance(ui["uiAmount"], Decimal)  # type: ignore[index]  # tidak pernah lewat float


def test_get_transaction_not_found_is_none() -> None:
    rpc, _ = _rpc(_const(rpc_ok(None)))

    assert rpc.get_transaction(SIG) is None


# --- error baca + retry --------------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_transient_http_is_retried_then_succeeds(status: int) -> None:
    calls = iter([_json({}, status), _json(rpc_ok(42))])
    clock = Clock()
    rpc, seen = _rpc(lambda _b: next(calls), clock)

    assert rpc.block_height() == 42
    assert len(seen) == 2
    assert clock.slept == [timedelta(milliseconds=500)]


def test_transient_http_gives_up_as_transient() -> None:
    rpc, seen = _rpc(_const({}, 503))

    with pytest.raises(SolanaRpcError) as info:
        rpc.block_height()
    assert info.value.transient is True
    assert len(seen) == 3


def test_devnet_rate_limit_body_is_transient() -> None:
    # devnet: HTTP 429 dengan body JSON-RPC {"code": 429, ...}
    body = rpc_error(429, "Too many requests for a specific RPC call")
    rpc, _ = _rpc(_const(body, 429))

    with pytest.raises(SolanaRpcError) as info:
        rpc.balance(OWNER)
    assert info.value.transient is True


def test_json_rpc_rate_limit_with_http_200_is_retried() -> None:
    calls = iter([_json(rpc_error(429, "Too many requests")), _json(rpc_ok(ctx(5)))])
    rpc, _ = _rpc(lambda _b: next(calls))

    assert rpc.balance(OWNER) == 5


def test_invalid_params_is_not_retried() -> None:
    rpc, seen = _rpc(_const(rpc_error(-32602, "Invalid param: WrongSize")))

    with pytest.raises(SolanaRpcError) as info:
        rpc.balance("notakey")
    assert info.value.transient is False
    assert info.value.code == -32602
    assert len(seen) == 1


def test_timeout_is_transient() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    clock = Clock()
    rpc = SolanaRpc(URL, client=httpx.Client(transport=httpx.MockTransport(boom)), clock=clock,
                    sleep=clock.sleep)  # fmt: skip

    with pytest.raises(SolanaRpcError) as info:
        rpc.block_height()
    assert info.value.transient is True


@pytest.mark.parametrize(
    "payload",
    [b"<html>", b'{"jsonrpc":"2.0","id":1}', b'{"jsonrpc":"2.0","result":"x","id":1}'],
)
def test_malformed_reads_are_not_transient(payload: bytes) -> None:
    rpc, _ = _rpc(lambda _b: httpx.Response(200, content=payload))

    with pytest.raises(SolanaRpcError) as info:
        rpc.block_height()
    assert info.value.transient is False


def test_balance_rejects_float_shaped_value() -> None:
    rpc, _ = _rpc(lambda _b: httpx.Response(200, content=b'{"result":{"value":1.5},"id":1}'))

    with pytest.raises(SolanaRpcError):
        rpc.balance(OWNER)


# --- kirim ---------------------------------------------------------------------------------------


def test_send_transaction_params_and_result() -> None:
    tx = signed_tx_b64()
    sig = signature_of(tx)
    rpc, seen = _rpc(_const(rpc_ok(sig)))

    assert rpc.send_transaction(tx) == sig
    assert seen[0]["method"] == "sendTransaction"
    config = {"encoding": "base64", "skipPreflight": False, "preflightCommitment": "confirmed",
              "maxRetries": 0}  # fmt: skip
    assert seen[0]["params"] == [tx, config]


def test_send_already_processed_returns_local_signature() -> None:
    tx = signed_tx_b64()
    err = rpc_error(-32002, "Transaction simulation failed: This transaction has already been "
                    "processed", {"err": "AlreadyProcessed", "logs": []})  # fmt: skip
    rpc, _ = _rpc(_const(err))

    assert rpc.send_transaction(tx) == signature_of(tx)


def test_send_mismatched_signature_is_uncertain() -> None:
    tx = signed_tx_b64()
    rpc, _ = _rpc(_const(rpc_ok(SIG)))

    with pytest.raises(SendUncertainError) as info:
        rpc.send_transaction(tx)
    assert info.value.signature == signature_of(tx)


def test_send_blockhash_not_found_is_rejected_and_not_retried() -> None:
    err = rpc_error(-32002, "Transaction simulation failed: Blockhash not found",
                    {"err": "BlockhashNotFound", "logs": []})  # fmt: skip
    rpc, seen = _rpc(_const(err))

    with pytest.raises(SendRejectedError) as info:
        rpc.send_transaction(signed_tx_b64())
    assert info.value.reason == "blockhash_not_found"
    assert len(seen) == 1


@pytest.mark.parametrize("status", [429, 500, 503])
def test_send_http_failure_is_uncertain_and_never_retried(status: int) -> None:
    tx = signed_tx_b64()
    rpc, seen = _rpc(_const({}, status))

    with pytest.raises(SendUncertainError) as info:
        rpc.send_transaction(tx)
    assert info.value.signature == signature_of(tx)
    assert len(seen) == 1


def test_send_timeout_is_uncertain() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    rpc = SolanaRpc(URL, client=httpx.Client(transport=httpx.MockTransport(boom)))

    with pytest.raises(SendUncertainError):
        rpc.send_transaction(signed_tx_b64())


def test_send_garbage_body_is_uncertain() -> None:
    rpc, _ = _rpc(lambda _b: httpx.Response(200, content=b"oops"))

    with pytest.raises(SendUncertainError):
        rpc.send_transaction(signed_tx_b64())


def test_send_unsigned_transaction_is_refused_locally() -> None:
    rpc, seen = _rpc(_const(rpc_ok(SIG)))

    with pytest.raises(ValueError, match="not signed"):
        rpc.send_transaction(signed_tx_b64(bytes(64)))
    assert seen == []


# --- konfirmasi ----------------------------------------------------------------------------------


class FakeChain:
    """Urutan (block height finalized, status) per putaran polling."""

    def __init__(
        self, steps: list[tuple[int, SignatureStatus | Exception | None]], clock: Clock
    ) -> None:
        self.steps = steps
        self.round = -1
        self.clock = clock
        self.sleep = clock.sleep
        self.height_commitments: list[Commitment | None] = []

    def block_height(self, commitment: Commitment | None = None) -> int:
        self.round = min(self.round + 1, len(self.steps) - 1)
        self.height_commitments.append(commitment)
        return self.steps[self.round][0]

    def signature_status(self, signature: str) -> SignatureStatus | None:
        status = self.steps[self.round][1]
        if isinstance(status, Exception):
            raise status
        return status


Step = tuple[int, SignatureStatus | Exception | None]


def _await(
    steps: list[Step], *, last_valid: int = 100, commitment: Commitment = "confirmed",
    timeout: int = 60,
) -> tuple[Confirmation, FakeChain]:  # fmt: skip
    chain = FakeChain(steps, Clock())
    result = await_confirmation(chain, SIG, last_valid, commitment=commitment,
                                timeout=timedelta(seconds=timeout))  # fmt: skip
    return result, chain


def test_confirmed_after_processed() -> None:
    result, chain = _await([(90, None), (91, SignatureStatus(5, "processed", None)),
                            (92, SignatureStatus(5, "confirmed", None))])  # fmt: skip

    assert result == Confirmation(ConfirmationKind.CONFIRMED, slot=5)
    assert chain.height_commitments == ["finalized"] * 3  # kedaluwarsa diukur di finalized


def test_finalized_target_waits_past_confirmed() -> None:
    steps: list[Step] = [(90, SignatureStatus(5, "confirmed", None)),
                         (91, SignatureStatus(5, "finalized", None))]  # fmt: skip
    result, _ = _await(steps, commitment="finalized")

    assert result.kind is ConfirmationKind.CONFIRMED


def test_failed_transaction() -> None:
    err = '{"InstructionError": [3, {"Custom": 6001}]}'
    result, _ = _await([(90, SignatureStatus(5, "processed", err)),
                        (91, SignatureStatus(5, "confirmed", err))])  # fmt: skip

    assert result == Confirmation(ConfirmationKind.FAILED, reason=err, slot=5)


def test_expired_only_after_height_passes_last_valid() -> None:
    result, chain = _await([(99, None), (100, None), (101, None)], last_valid=100)

    assert result == Confirmation(ConfirmationKind.EXPIRED)
    assert chain.round == 2  # height == lastValid masih bisa mendarat: belum kedaluwarsa


def test_landed_transaction_is_never_expired() -> None:
    landed = SignatureStatus(5, "processed", None)
    result, _ = _await([(101, landed), (102, landed), (103, SignatureStatus(5, "confirmed", None))])

    assert result.kind is ConfirmationKind.CONFIRMED


def test_timeout_is_unknown_not_expired() -> None:
    result, chain = _await([(50, None)], timeout=10)

    assert result == Confirmation(ConfirmationKind.UNKNOWN)
    assert chain.clock.now - T0 >= timedelta(seconds=10)


def test_transient_errors_keep_polling() -> None:
    flaky = SolanaRpcError("busy", transient=True)
    result, _ = _await([(90, flaky), (91, SignatureStatus(5, "confirmed", None))])

    assert result.kind is ConfirmationKind.CONFIRMED


def test_transient_errors_until_timeout_are_unknown() -> None:
    result, _ = _await([(101, SolanaRpcError("busy", transient=True))], timeout=6)

    assert result.kind is ConfirmationKind.UNKNOWN


def test_permanent_error_propagates() -> None:
    with pytest.raises(SolanaRpcError):
        _await([(90, SolanaRpcError("bad", transient=False))])


def test_await_confirmation_over_http() -> None:
    def handler(body: dict[str, object]) -> httpx.Response:
        if body["method"] == "getBlockHeight":
            return _json(rpc_ok(508144186))
        return _json(rpc_ok(ctx([{"confirmationStatus": "confirmed", "confirmations": 1,
                                  "err": None, "slot": 3, "status": {"Ok": None}}])))  # fmt: skip

    rpc, _ = _rpc(handler)

    result = await_confirmation(rpc, SIG, 508144336, timeout=timedelta(seconds=30))

    assert result == Confirmation(ConfirmationKind.CONFIRMED, slot=3)


# --- bentuk respons rusak ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "result"),
    [
        (lambda r: r.token_balances(OWNER, USDC), ctx({"not": "a list"})),
        (lambda r: r.token_balances(OWNER, USDC), ctx([{"pubkey": "x"}])),
        (lambda r: r.signature_status(SIG), ctx([])),
        (lambda r: r.signature_status(SIG), ctx(["str"])),
        (lambda r: r.signature_status(SIG), ctx([{"slot": 1, "confirmationStatus": "rooted"}])),
        (lambda r: r.balance(OWNER), {"no": "value"}),
        (lambda r: r.latest_blockhash(), ctx({"blockhash": "", "lastValidBlockHeight": 1})),
        (lambda r: r.get_transaction(SIG), "not an object"),
    ],
)
def test_malformed_result_shapes_are_rejected(
    call: Callable[[SolanaRpc], object], result: object
) -> None:
    rpc, _ = _rpc(_const(rpc_ok(result)))

    with pytest.raises(SolanaRpcError) as info:
        call(rpc)
    assert info.value.transient is False


def test_attempts_must_be_positive() -> None:
    with pytest.raises(ValueError, match="attempts"):
        SolanaRpc(URL, attempts=0)
