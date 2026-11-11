"""Konfirmasi transaksi Solana (#134): EXPIRED hanya dengan bukti kuat, UNKNOWN bila ragu."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from taos.venues.solana_codec import SolanaRpcError
from taos.venues.solana_confirm import (
    Confirmation,
    ConfirmationKind,
    ExpiryPolicy,
    await_confirmation,
)
from taos.venues.solana_rpc import Commitment, SignatureStatus, SolanaRpc
from tests.unit.venues.solana_fixtures import SIG, Json, ctx, failed_tx, rpc_ok, swap_tx

T0 = datetime(2026, 11, 11, tzinfo=UTC)
LAST_VALID = 100
PAST = LAST_VALID + 32  # cukup jauh di atas lastValid (margin bawaan)

Step = tuple[int, SignatureStatus | Exception | None]


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, delay: timedelta) -> None:
        self.now += delay


class FakeChain:
    """Per putaran polling: (tinggi blok finalized, status). Langkah terakhir berulang."""

    def __init__(
        self, steps: list[Step], *, finalized_tx: Json | None = None, blockhash_valid: bool = False
    ) -> None:
        self.steps = steps
        self.round = -1
        self.polls = 0
        clock = Clock()
        self.clock = clock
        self.sleep = clock.sleep
        self.finalized_tx = finalized_tx
        self.blockhash_valid = blockhash_valid
        self.height_commitments: list[Commitment | None] = []
        self.tx_lookups: list[Commitment | None] = []
        self.blockhash_checks: list[str] = []

    def block_height(self, commitment: Commitment | None = None) -> int:
        self.polls += 1
        self.round = min(self.round + 1, len(self.steps) - 1)
        self.height_commitments.append(commitment)
        return self.steps[self.round][0]

    def signature_status(self, signature: str) -> SignatureStatus | None:
        status = self.steps[self.round][1]
        if isinstance(status, Exception):
            raise status
        return status

    def get_transaction(self, signature: str, commitment: Commitment | None = None) -> Json | None:
        self.tx_lookups.append(commitment)
        return self.finalized_tx

    def is_blockhash_valid(self, blockhash: str) -> bool:
        self.blockhash_checks.append(blockhash)
        return self.blockhash_valid


def _await(
    chain: FakeChain,
    *,
    commitment: Commitment = "confirmed",
    timeout: int = 60,
    blockhash: str | None = None,
) -> Confirmation:
    return await_confirmation(chain, SIG, LAST_VALID, commitment=commitment,
                              timeout=timedelta(seconds=timeout), blockhash=blockhash)  # fmt: skip


def _landed(level: Commitment, err: str | None = None) -> SignatureStatus:
    return SignatureStatus(5, level, err)


# --- mendarat ----------------------------------------------------------------


def test_confirmed_after_processed() -> None:
    chain = FakeChain([(90, None), (91, _landed("processed")), (92, _landed("confirmed"))])

    assert _await(chain) == Confirmation(ConfirmationKind.CONFIRMED, slot=5)
    assert chain.height_commitments == ["finalized"] * 3  # kedaluwarsa diukur di finalized


def test_finalized_target_waits_past_confirmed() -> None:
    chain = FakeChain([(90, _landed("confirmed")), (91, _landed("finalized"))])

    assert _await(chain, commitment="finalized").kind is ConfirmationKind.CONFIRMED
    assert chain.round == 1


def test_failed_transaction() -> None:
    err = '{"InstructionError": [3, {"Custom": 6001}]}'
    chain = FakeChain([(90, _landed("processed", err)), (91, _landed("confirmed", err))])

    assert _await(chain) == Confirmation(ConfirmationKind.FAILED, reason=err, slot=5)
    assert chain.round == 1  # error di processed belum final


def test_landed_transaction_is_never_expired() -> None:
    chain = FakeChain([(PAST, _landed("processed")), (PAST + 1, _landed("processed")),
                       (PAST + 2, _landed("confirmed"))])  # fmt: skip

    assert _await(chain).kind is ConfirmationKind.CONFIRMED


# --- EXPIRED ----------------------------------------------------------------


def test_expired_needs_consecutive_polls_and_final_lookup() -> None:
    chain = FakeChain([(PAST, None)])

    assert _await(chain) == Confirmation(ConfirmationKind.EXPIRED)
    assert chain.polls == 2  # dua putaran berturut-turut
    assert chain.tx_lookups == ["finalized"]


def test_single_observation_past_last_valid_is_not_enough() -> None:
    chain = FakeChain([(PAST, None), (PAST + 1, _landed("confirmed"))])

    assert _await(chain).kind is ConfirmationKind.CONFIRMED
    assert chain.tx_lookups == []


def test_streak_resets_when_signature_reappears() -> None:
    chain = FakeChain([(PAST, None), (PAST + 1, _landed("processed")), (PAST + 2, None),
                       (PAST + 3, None)])  # fmt: skip

    assert _await(chain).kind is ConfirmationKind.EXPIRED
    assert chain.round == 3


def test_height_within_margin_never_expires() -> None:
    chain = FakeChain([(LAST_VALID + 1, None)])

    result = _await(chain, timeout=20)

    assert result == Confirmation(ConfirmationKind.UNKNOWN, reason="timeout")
    assert chain.tx_lookups == []


def test_height_equal_to_last_valid_is_not_expired() -> None:
    chain = FakeChain([(LAST_VALID, None)])

    assert _await(chain, timeout=10).kind is ConfirmationKind.UNKNOWN


def test_poll_at_last_valid_does_not_count_toward_expiry_streak() -> None:
    chain = FakeChain([(LAST_VALID, None), (PAST, None)])

    assert _await(chain).kind is ConfirmationKind.EXPIRED
    assert chain.polls == 3  # dua pengamatan DI ATAS lastValid sesudah putaran pertama


def test_stale_status_with_landed_transaction_is_not_expired() -> None:
    """Node belum me-replay: status kosong, padahal transaksi sudah final."""
    chain = FakeChain([(PAST, None)], finalized_tx=swap_tx())

    assert _await(chain) == Confirmation(ConfirmationKind.CONFIRMED, slot=521008446)


def test_stale_status_with_landed_failed_transaction_is_failed() -> None:
    chain = FakeChain([(PAST, None)], finalized_tx=failed_tx())

    result = _await(chain)

    assert result.kind is ConfirmationKind.FAILED
    assert result.reason == '{"InstructionError": [3, {"Custom": 6001}]}'


def test_still_valid_blockhash_blocks_expiry() -> None:
    chain = FakeChain([(PAST, None)], blockhash_valid=True)

    result = _await(chain, timeout=20, blockhash="Bh")

    assert result.kind is ConfirmationKind.UNKNOWN
    assert chain.blockhash_checks
    assert set(chain.blockhash_checks) == {"Bh"}


def test_invalid_blockhash_confirms_expiry() -> None:
    chain = FakeChain([(PAST, None)], blockhash_valid=False)

    assert _await(chain, blockhash="Bh").kind is ConfirmationKind.EXPIRED
    assert chain.blockhash_checks == ["Bh"]


def test_expiry_policy_requires_two_polls() -> None:
    with pytest.raises(ValueError, match="polls"):
        ExpiryPolicy(polls=1)


# --- UNKNOWN ----------------------------------------------------------------


def test_timeout_is_unknown_not_expired() -> None:
    chain = FakeChain([(50, None)])

    assert _await(chain, timeout=10) == Confirmation(ConfirmationKind.UNKNOWN, reason="timeout")
    assert chain.clock.now - T0 >= timedelta(seconds=10)


def test_transient_errors_keep_polling() -> None:
    chain = FakeChain([(90, SolanaRpcError("busy", transient=True)), (91, _landed("confirmed"))])

    assert _await(chain).kind is ConfirmationKind.CONFIRMED


def test_transient_error_breaks_the_expiry_streak() -> None:
    busy = SolanaRpcError("busy", transient=True)
    chain = FakeChain([(PAST, None), (PAST, busy), (PAST, None), (PAST, None)])

    assert _await(chain).kind is ConfirmationKind.EXPIRED
    assert chain.polls == 4  # bukan 3: putaran error memutus rangkaian


def test_transient_errors_until_timeout_are_unknown() -> None:
    chain = FakeChain([(PAST, SolanaRpcError("busy", transient=True))])

    assert _await(chain, timeout=6).kind is ConfirmationKind.UNKNOWN


def test_permanent_error_is_unknown_with_reason() -> None:
    chain = FakeChain([(90, SolanaRpcError("bad params", transient=False))])

    result = _await(chain)

    assert result.kind is ConfirmationKind.UNKNOWN
    assert result.reason is not None
    assert "bad params" in result.reason


def test_malformed_finalized_transaction_is_unknown() -> None:
    chain = FakeChain([(PAST, None)], finalized_tx={"slot": 1})

    assert _await(chain).kind is ConfirmationKind.UNKNOWN


# --- lewat HTTP ----------------------------------------------------------------


def _http_rpc(responses: dict[str, object]) -> tuple[SolanaRpc, list[dict[str, object]]]:
    seen: list[dict[str, object]] = []
    clock = Clock()

    def transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(200, content=json.dumps(rpc_ok(responses[body["method"]])).encode())

    client = httpx.Client(transport=httpx.MockTransport(transport))
    return SolanaRpc("https://rpc.test", client=client, clock=clock, sleep=clock.sleep), seen


def test_await_confirmation_over_http_confirmed() -> None:
    status = {"confirmationStatus": "confirmed", "confirmations": 1, "err": None, "slot": 3,
              "status": {"Ok": None}}  # fmt: skip
    rpc, _ = _http_rpc({"getBlockHeight": 508144186, "getSignatureStatuses": ctx([status])})

    result = await_confirmation(rpc, SIG, 508144336, timeout=timedelta(seconds=30))

    assert result == Confirmation(ConfirmationKind.CONFIRMED, slot=3)


def test_await_confirmation_over_http_expired() -> None:
    rpc, seen = _http_rpc({"getBlockHeight": 508144400, "getSignatureStatuses": ctx([None]),
                           "getTransaction": None, "isBlockhashValid": ctx(False)})  # fmt: skip

    result = await_confirmation(rpc, SIG, 508144336, timeout=timedelta(seconds=30),
                                blockhash="CXNaZxdyQQaVJjkA5FqY3YGNWqjMnLbdMok")  # fmt: skip

    assert result == Confirmation(ConfirmationKind.EXPIRED)
    lookups = [b for b in seen if b["method"] == "getTransaction"]
    assert lookups[0]["params"] == [SIG, {"encoding": "jsonParsed", "commitment": "finalized",
                                          "maxSupportedTransactionVersion": 0}]  # fmt: skip
