"""Fill swap dari metadata transaksi Solana (#134): jumlah eksak, fee, sewa, tanpa uiAmount."""

from decimal import Decimal
from typing import cast

import pytest

from taos.venues.solana_codec import NATIVE_MINT, SolanaRpcError
from taos.venues.solana_fills import TxBalanceChanges, fills_from_transaction
from tests.unit.venues.solana_fixtures import (
    FEE,
    OWNER,
    PAYER,
    POOL,
    RENT,
    SIG,
    USDC,
    WSOL,
    Json,
    failed_tx,
    reverse_swap_closing_ata_tx,
    reverse_swap_tx,
    swap_tx,
    third_party_swap_tx,
    token_balance,
)

D = Decimal


def _fills(tx: Json, owner: str = OWNER, mints: tuple[str, ...] = (WSOL, USDC)) -> TxBalanceChanges:
    return fills_from_transaction(tx, owner, mints, signature=SIG)


def _meta(tx: Json) -> Json:
    return cast("Json", tx["meta"])


def test_swap_sol_to_usdc_amounts_are_exact_and_exclude_fee_and_rent() -> None:
    changes = _fills(swap_tx())

    assert changes.deltas == {WSOL: D("-0.5"), USDC: D("81.234567")}
    assert changes.fee_lamports == FEE
    assert changes.fee_payer_is_owner is True
    assert changes.rent_lamports == RENT  # owner membiayai sewa ATA baru: bukan harga swap
    assert changes.signature == SIG
    assert changes.slot == 521008446
    assert changes.failed is False


def test_swap_view_gives_spent_received_and_fee() -> None:
    swap = _fills(swap_tx()).swap(WSOL, USDC)

    assert swap.input_spent == D("0.5")
    assert swap.output_received == D("81.234567")
    assert swap.fee_lamports == FEE
    assert swap.fee_sol == D("0.000012155")
    assert swap.signature == SIG


def test_third_party_funded_ata_rent_is_not_credited_to_owner() -> None:
    changes = _fills(third_party_swap_tx())

    assert changes.deltas == {WSOL: D("-0.5"), USDC: D("81.234567")}
    assert changes.rent_lamports == 0
    assert changes.fee_payer_is_owner is False


def test_payer_view_of_third_party_swap_sees_only_fee_and_rent_spent() -> None:
    changes = _fills(third_party_swap_tx(), owner=PAYER, mints=(WSOL,))

    assert changes.deltas == {WSOL: D(-RENT).scaleb(-9)}  # sewa ATA orang lain = pengeluaran
    assert changes.fee_payer_is_owner is True


def test_reverse_swap_usdc_to_sol_with_existing_account() -> None:
    changes = _fills(reverse_swap_tx(), mints=(USDC, NATIVE_MINT))

    assert changes.deltas == {USDC: D("-81.234567"), WSOL: D("0.49")}
    assert changes.rent_lamports == 0
    swap = changes.swap(USDC, WSOL)
    assert (swap.input_spent, swap.output_received) == (D("81.234567"), D("0.49"))


def test_closing_owner_ata_returns_rent_outside_swap_amount() -> None:
    changes = _fills(reverse_swap_closing_ata_tx(), mints=(USDC, WSOL))

    assert changes.deltas == {USDC: D("-81.234567"), WSOL: D("0.49")}
    assert changes.rent_lamports == -RENT


def test_ui_amount_is_never_used() -> None:
    """Fixture memberi uiAmount/uiAmountString yang salah; hasil tetap dari `amount` integer."""
    tx = swap_tx()
    post = cast("list[Json]", _meta(tx)["postTokenBalances"])
    post[0] = token_balance(2, USDC, OWNER, "81234567", 6, 99999.0)

    assert _fills(tx, mints=(USDC,)).deltas[USDC] == D("81.234567")


@pytest.mark.parametrize("bad", [81234567, 81.234567, "81.234567", "-5", "", "1e3"])
def test_non_integer_string_amount_is_rejected(bad: object) -> None:
    tx = swap_tx()
    post = cast("list[Json]", _meta(tx)["postTokenBalances"])
    cast("Json", post[0]["uiTokenAmount"])["amount"] = bad

    with pytest.raises(SolanaRpcError, match="amount"):
        _fills(tx, mints=(USDC,))


def test_other_owners_token_accounts_are_ignored() -> None:
    changes = _fills(swap_tx(), owner=POOL, mints=(USDC,))

    assert changes.deltas[USDC] == D("-81.234567")
    assert changes.fee_payer_is_owner is False


def test_string_account_keys_are_supported() -> None:
    tx = swap_tx()
    message = cast("Json", cast("Json", tx["transaction"])["message"])
    message["accountKeys"] = [k["pubkey"] for k in cast("list[Json]", message["accountKeys"])]

    assert _fills(tx).deltas[WSOL] == D("-0.5")


def test_mint_without_owner_accounts_has_zero_delta() -> None:
    other = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

    assert _fills(swap_tx(), mints=(other,)).deltas[other] == D(0)


def test_failed_close_account_is_rolled_back_and_not_credited() -> None:
    tx = reverse_swap_closing_ata_tx()
    meta = _meta(tx)
    meta["err"] = {"InstructionError": [2, {"Custom": 6001}]}
    meta["postBalances"] = [1_000_000_000 - FEE, 0, RENT, 100_502_039_280, RENT, 1]
    meta["postTokenBalances"] = meta["preTokenBalances"]

    changes = _fills(tx, mints=(USDC, WSOL))

    assert changes.rent_lamports == 0
    assert changes.deltas == {USDC: D(0), WSOL: D(0)}


def test_failed_transaction_exposes_fee_and_ignores_rolled_back_rent() -> None:
    changes = _fills(failed_tx())

    assert changes.failed is True
    assert changes.err == '{"InstructionError": [3, {"Custom": 6001}]}'
    assert changes.fee_lamports == FEE
    assert changes.fee_sol == D("0.000012155")
    assert changes.rent_lamports == 0
    assert changes.deltas == {WSOL: D(0), USDC: D(0)}
    with pytest.raises(ValueError, match="failed"):
        changes.swap(WSOL, USDC)


def test_swap_view_rejects_wrong_direction() -> None:
    with pytest.raises(ValueError, match="not a swap"):
        _fills(swap_tx()).swap(USDC, WSOL)


def test_swap_view_requires_requested_mints() -> None:
    changes = _fills(swap_tx(), mints=(USDC,))

    with pytest.raises(ValueError, match="not requested"):
        changes.swap(WSOL, USDC)


def test_signature_must_match_requested_transaction() -> None:
    with pytest.raises(SolanaRpcError, match="signature"):
        fills_from_transaction(swap_tx(), OWNER, [WSOL], signature="OtherSig")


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
        _fills(tx)
    assert info.value.transient is False
