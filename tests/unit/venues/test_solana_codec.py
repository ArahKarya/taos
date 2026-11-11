"""Codec Solana (#134): angka eksak, signature/blockhash, klasifikasi error."""

import base64
from decimal import Decimal

import pytest

from taos.venues.solana_codec import (
    SendRejectedError,
    SendUncertainError,
    TokenAccount,
    b58encode,
    blockhash_of,
    classify_read_error,
    classify_send_error,
    signature_of,
    to_decimal,
)
from tests.unit.venues.solana_fixtures import (
    BLOCKHASH_BYTES,
    SIG,
    USDC,
    message_bytes,
    signed_tx_b64,
)

D = Decimal


# --- konversi bilangan bulat → Decimal --------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "decimals", "expected"),
    [
        (81234567, 6, "81.234567"),
        (1, 9, "0.000000001"),
        (0, 6, "0"),
        (18446744073709551615, 9, "18446744073.709551615"),  # u64 maks: tidak ada pembulatan
        (-500000000, 9, "-0.5"),
    ],
)
def test_to_decimal_is_exact(raw: int, decimals: int, expected: str) -> None:
    assert to_decimal(raw, decimals) == D(expected)


def test_token_account_value_comes_from_integer_amount() -> None:
    account = TokenAccount(address="a", mint=USDC, amount=229346657, decimals=6)

    assert account.value == D("229.346657")


# --- signature ---------------------------------------------------------------------------------


def test_base58_known_vectors() -> None:
    assert b58encode(b"Hello World!") == "2NEpo7TZRRrLZSi2U"
    assert b58encode(b"\x00\x00\x01") == "112"
    assert b58encode(b"") == ""


def test_signature_of_signed_transaction() -> None:
    raw = bytes(range(1, 65))

    assert signature_of(signed_tx_b64(raw)) == b58encode(raw)


@pytest.mark.parametrize(
    "tx",
    [
        signed_tx_b64(bytes(64)),  # belum ditandatangani
        "AA==",  # nol tanda tangan
        "AQID",  # terpotong
        "not base64!!",
    ],
)
def test_signature_of_rejects_unsigned_or_malformed(tx: str) -> None:
    with pytest.raises(ValueError, match=r"base64|signature|signed|truncated"):
        signature_of(tx)


# --- klasifikasi error -------------------------------------------------------------------------


def _sim(err: object, logs: list[str] | None = None) -> dict[str, object]:
    return {
        "code": -32002,
        "message": "Transaction simulation failed",
        "data": {"err": err, "logs": logs or [], "accounts": None, "unitsConsumed": 0},
    }


@pytest.mark.parametrize(
    ("error", "reason", "transient", "safe"),
    [
        # blockhash basi bisa berarti salinan lama sudah lama beredar: TIDAK aman dibangun ulang
        (_sim("BlockhashNotFound"), "blockhash_not_found", True, False),
        (_sim("InsufficientFundsForFee"), "insufficient_funds", False, False),
        # #141, bentuk nyata devnet: wallet yang belum pernah didanai = AccountNotFound, logs []
        (_sim("AccountNotFound", []), "insufficient_funds", False, False),
        (_sim({"InsufficientFundsForRent": {"account_index": 2}}), "insufficient_funds", False,
         False),
        (_sim({"InstructionError": [2, {"Custom": 1}]},
              ["Program log: Error: insufficient funds"]), "insufficient_funds", False, False),
        (_sim({"InstructionError": [0, {"Custom": 1}]},
              ["Transfer: insufficient lamports 10, need 20"]), "insufficient_funds", False, False),
        (_sim({"InstructionError": [3, {"Custom": 6001}]}), "simulation_failed", False, False),
        ({"code": -32003, "message": "Transaction signature verification failure"},
         "signature_invalid", False, True),
        ({"code": -32005, "message": "Node is unhealthy", "data": {"numSlotsBehind": 40}},
         "node_unhealthy", True, False),
        ({"code": -32602, "message": "invalid transaction: Transaction failed to sanitize"},
         "invalid_request", False, True),
        ({"code": -32602, "message": "Invalid params: unknown field `foo`"},
         "invalid_request", False, False),
    ],
)  # fmt: skip
def test_send_rejections_and_rebuild_safety(
    error: dict[str, object], reason: str, transient: bool, safe: bool
) -> None:
    result = classify_send_error(error, SIG)

    assert isinstance(result, SendRejectedError)
    assert result.reason == reason
    assert result.transient is transient
    assert result.safe_to_rebuild is safe
    assert result.signature == SIG


def test_already_processed_means_landed() -> None:
    assert classify_send_error(_sim("AlreadyProcessed"), SIG) is None


@pytest.mark.parametrize(
    "error",
    [
        {"code": -32000, "message": "something new"},
        {"code": 429, "message": "Too many requests for a specific RPC call"},
        {"message": "no code"},
        "not an object",
    ],
)
def test_unknown_send_errors_are_uncertain(error: object) -> None:
    result = classify_send_error(error, SIG)

    assert isinstance(result, SendUncertainError)
    assert result.signature == SIG
    assert result.transient is True
    assert result.safe_to_rebuild is False


@pytest.mark.parametrize(
    ("code", "transient"),
    [(429, True), (-32005, True), (-32004, True), (-32014, True), (-32602, False),
     (-32015, False), (-32601, False)],
)  # fmt: skip
def test_read_error_classification(code: int, transient: bool) -> None:
    result = classify_read_error({"code": code, "message": "m"}, "getBalance")

    assert result.transient is transient
    assert result.code == code
    assert "getBalance" in str(result)


def test_signature_of_reads_multi_byte_signature_count() -> None:
    raw = bytes(range(1, 65))
    # compact-u16 0x80 0x01 = 128 tanda tangan; yang pertama tetap fee payer
    tx = base64.b64encode(b"\x80\x01" + raw + bytes(range(1, 65)) * 127 + b"msg").decode()

    assert signature_of(tx) == b58encode(raw)


def test_signature_of_rejects_overlong_compact_u16() -> None:
    with pytest.raises(ValueError, match="compact-u16"):
        signature_of(base64.b64encode(b"\xff\xff\xff" + bytes(64)).decode())


@pytest.mark.parametrize("versioned", [True, False])
def test_blockhash_of_legacy_and_v0(versioned: bool) -> None:
    assert blockhash_of(signed_tx_b64(versioned=versioned)) == b58encode(BLOCKHASH_BYTES)


def test_blockhash_of_rejects_truncated_message() -> None:
    message = message_bytes(versioned=True)[:40]
    tx = base64.b64encode(bytes([1]) + bytes(range(1, 65)) + message).decode()

    with pytest.raises(ValueError, match="truncated"):
        blockhash_of(tx)
