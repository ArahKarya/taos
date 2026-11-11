"""Codec Solana (#134): jumlah eksak dari metadata transaksi, signature, klasifikasi error."""

import base64
import copy
from decimal import Decimal

import pytest

from taos.venues.solana_codec import (
    NATIVE_MINT,
    SendRejectedError,
    SendUncertainError,
    SolanaRpcError,
    TokenAccount,
    b58encode,
    classify_read_error,
    classify_send_error,
    fills_from_transaction,
    signature_of,
    to_decimal,
)
from tests.unit.venues.solana_fixtures import (
    FEE,
    OWNER,
    POOL,
    RENT,
    SIG,
    USDC,
    WSOL,
    reverse_swap_tx,
    signed_tx_b64,
    swap_tx,
    token_balance,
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


# --- fill dari metadata transaksi -------------------------------------------------------------


def test_swap_sol_to_usdc_amounts_are_exact_and_exclude_fee_and_rent() -> None:
    changes = fills_from_transaction(swap_tx(), OWNER, [WSOL, USDC])

    assert changes.deltas == {WSOL: D("-0.5"), USDC: D("81.234567")}
    assert changes.fee_lamports == FEE
    assert changes.fee_payer_is_owner is True
    assert changes.rent_lamports == RENT  # sewa ATA baru masih milik owner, bukan harga swap
    assert changes.signature == SIG
    assert changes.slot == 521008446
    assert changes.err is None


def test_swap_view_gives_spent_received_and_fee() -> None:
    swap = fills_from_transaction(swap_tx(), OWNER, [WSOL, USDC]).swap(WSOL, USDC)

    assert swap.input_spent == D("0.5")
    assert swap.output_received == D("81.234567")
    assert swap.fee_lamports == FEE
    assert swap.fee_sol == D("0.000012155")
    assert swap.signature == SIG


def test_reverse_swap_usdc_to_sol_with_existing_account() -> None:
    changes = fills_from_transaction(reverse_swap_tx(), OWNER, [USDC, NATIVE_MINT])

    assert changes.deltas == {USDC: D("-81.234567"), WSOL: D("0.49")}
    assert changes.rent_lamports == 0
    swap = changes.swap(USDC, WSOL)
    assert (swap.input_spent, swap.output_received) == (D("81.234567"), D("0.49"))


def test_ui_amount_is_never_used() -> None:
    """Fixture memberi uiAmount/uiAmountString yang salah; hasil tetap dari `amount` integer."""
    tx = swap_tx()
    meta = tx["meta"]
    assert isinstance(meta, dict)
    post = meta["postTokenBalances"]
    assert isinstance(post, list)
    post[0] = token_balance(2, USDC, OWNER, "81234567", 6, 99999.0)

    assert fills_from_transaction(tx, OWNER, [USDC]).deltas[USDC] == D("81.234567")


@pytest.mark.parametrize("bad", [81234567, 81.234567, "81.234567", "-5", "", "1e3"])
def test_non_integer_string_amount_is_rejected(bad: object) -> None:
    tx = swap_tx()
    meta = tx["meta"]
    assert isinstance(meta, dict)
    post = meta["postTokenBalances"]
    assert isinstance(post, list)
    post[0] = token_balance(2, USDC, OWNER, "0", 6, None)
    entry = post[0]
    assert isinstance(entry, dict)
    ui = entry["uiTokenAmount"]
    assert isinstance(ui, dict)
    ui["amount"] = bad

    with pytest.raises(SolanaRpcError, match="amount"):
        fills_from_transaction(tx, OWNER, [USDC])


def test_other_owners_token_accounts_are_ignored() -> None:
    changes = fills_from_transaction(swap_tx(), POOL, [USDC])

    assert changes.deltas[USDC] == D("-81.234567")
    assert changes.fee_payer_is_owner is False


def test_fee_is_not_added_back_when_owner_does_not_pay_it() -> None:
    tx = swap_tx()
    message = tx["transaction"]
    assert isinstance(message, dict)
    keys = message["message"]
    assert isinstance(keys, dict)
    account_keys = keys["accountKeys"]
    assert isinstance(account_keys, list)
    account_keys.insert(0, {"pubkey": "Payer111", "signer": True})
    meta = tx["meta"]
    assert isinstance(meta, dict)
    meta["preBalances"] = [10_000_000, *meta["preBalances"]]  # type: ignore[misc]
    meta["postBalances"] = [10_000_000 - FEE, *meta["postBalances"]]  # type: ignore[misc]
    for entry in [*meta["preTokenBalances"], *meta["postTokenBalances"]]:  # type: ignore[misc]
        entry["accountIndex"] += 1  # type: ignore[index]
    # owner sekarang hanya membayar 0,5 SOL + sewa; fee dibayar Payer111
    meta["postBalances"][1] += FEE  # type: ignore[index]

    changes = fills_from_transaction(tx, OWNER, [WSOL])

    assert changes.fee_payer_is_owner is False
    assert changes.deltas[WSOL] == D("-0.5")


def test_string_account_keys_are_supported() -> None:
    tx = swap_tx()
    message = tx["transaction"]
    assert isinstance(message, dict)
    inner = message["message"]
    assert isinstance(inner, dict)
    keys = inner["accountKeys"]
    assert isinstance(keys, list)
    inner["accountKeys"] = [k["pubkey"] for k in keys]  # type: ignore[index]

    assert fills_from_transaction(tx, OWNER, [WSOL]).deltas[WSOL] == D("-0.5")


def test_mint_without_owner_accounts_has_zero_delta() -> None:
    other = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

    assert fills_from_transaction(swap_tx(), OWNER, [other]).deltas[other] == D(0)


def test_failed_transaction_reports_error_and_refuses_swap_view() -> None:
    tx = copy.deepcopy(reverse_swap_tx())
    meta = tx["meta"]
    assert isinstance(meta, dict)
    meta["err"] = {"InstructionError": [3, {"Custom": 6001}]}
    meta["preTokenBalances"] = meta["postTokenBalances"] = []
    meta["postBalances"] = [1_000_000_000 - FEE, 0, RENT, 100_502_039_280, RENT, 1]

    changes = fills_from_transaction(tx, OWNER, [USDC, WSOL])

    assert changes.err == '{"InstructionError": [3, {"Custom": 6001}]}'
    assert changes.fee_lamports == FEE
    assert changes.deltas == {USDC: D(0), WSOL: D(0)}
    with pytest.raises(ValueError, match="failed"):
        changes.swap(USDC, WSOL)


def test_swap_view_rejects_wrong_direction() -> None:
    changes = fills_from_transaction(swap_tx(), OWNER, [WSOL, USDC])

    with pytest.raises(ValueError, match="not a swap"):
        changes.swap(USDC, WSOL)


def test_swap_view_requires_requested_mints() -> None:
    changes = fills_from_transaction(swap_tx(), OWNER, [USDC])

    with pytest.raises(KeyError):
        changes.swap(WSOL, USDC)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda tx: tx.pop("meta"),
        lambda tx: tx.__setitem__("meta", None),
        lambda tx: tx["meta"].__setitem__("fee", "5000"),
        lambda tx: tx["meta"].__setitem__("preBalances", [1]),
        lambda tx: tx["meta"].__setitem__("postBalances", [1.5] * 6),
    ],
)
def test_malformed_transaction_is_rejected(mutate: object) -> None:
    tx = swap_tx()
    assert callable(mutate)
    mutate(tx)

    with pytest.raises(SolanaRpcError) as info:
        fills_from_transaction(tx, OWNER, [WSOL])
    assert info.value.transient is False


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
    ("error", "reason", "transient"),
    [
        (_sim("BlockhashNotFound"), "blockhash_not_found", True),
        (_sim("InsufficientFundsForFee"), "insufficient_funds", False),
        (_sim({"InsufficientFundsForRent": {"account_index": 2}}), "insufficient_funds", False),
        (
            _sim({"InstructionError": [2, {"Custom": 1}]},
                 ["Program log: Error: insufficient funds"]),
            "insufficient_funds",
            False,
        ),
        (
            _sim({"InstructionError": [0, {"Custom": 1}]},
                 ["Transfer: insufficient lamports 10, need 20"]),
            "insufficient_funds",
            False,
        ),
        (_sim({"InstructionError": [3, {"Custom": 6001}]}), "simulation_failed", False),
        ({"code": -32003, "message": "Transaction signature verification failure"},
         "signature_invalid", False),
        ({"code": -32005, "message": "Node is unhealthy", "data": {"numSlotsBehind": 40}},
         "node_unhealthy", True),
        ({"code": -32602, "message": "invalid transaction: Transaction failed to sanitize"},
         "invalid_request", False),
    ],
)  # fmt: skip
def test_send_errors_that_prove_the_transaction_was_not_delivered(
    error: dict[str, object], reason: str, transient: bool
) -> None:
    result = classify_send_error(error, SIG)

    assert isinstance(result, SendRejectedError)
    assert result.reason == reason
    assert result.transient is transient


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
    tx = base64.b64encode(b"\x80\x01" + raw + bytes(64)).decode()

    assert signature_of(tx) == b58encode(raw)


def test_signature_of_rejects_overlong_compact_u16() -> None:
    with pytest.raises(ValueError, match="compact-u16"):
        signature_of(base64.b64encode(b"\xff\xff\xff" + bytes(64)).decode())
