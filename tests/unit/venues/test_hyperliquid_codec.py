"""Aturan harga/qty, cloid, dan status Hyperliquid (F6L-1), tanpa jaringan."""

import re
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from taos.venues.base import VenueError
from taos.venues.hyperliquid_codec import (
    clean_error,
    client_id_of,
    cloid_of,
    floor_qty,
    order_status,
    round_price,
)

D = Decimal
TAOS_CID = "taos-1a2b3c-0123456789ab-e1"


@pytest.mark.parametrize(
    ("price", "sz_decimals", "side", "expected"),
    [
        ("75602.75", 5, "buy", "75602"),  # 5 angka penting: tanpa desimal
        ("75602.75", 5, "sell", "75603"),
        ("123456.7", 5, "buy", "123456"),  # bilangan bulat selalu boleh (> 5 angka penting)
        ("123456.7", 5, "sell", "123457"),
        ("1979.95", 4, "buy", "1979.9"),
        ("1979.95", 4, "sell", "1980"),
        ("0.0683274", 0, "buy", "0.068327"),  # 5 angka penting = 6 desimal
        ("0.0683274", 0, "sell", "0.068328"),
        ("9.999951", 2, "sell", "10"),  # naik melewati pangkat sepuluh
        ("1.234567", 1, "buy", "1.2345"),  # 5 angka penting lebih ketat dari 6 - 1 desimal
        ("0.00001234567", 0, "buy", "0.000012"),  # batas 6 - szDecimals lebih ketat
        ("0.00001234567", 0, "sell", "0.000013"),
        ("12.3456", 3, "buy", "12.345"),
        ("12.3456", 4, "buy", "12.34"),  # 6 - 4 = 2 desimal
        ("100", 2, "buy", "100"),
    ],
)
def test_price_rounding_sig_figs_and_decimals(
    price: str, sz_decimals: int, side: str, expected: str
) -> None:
    result = round_price(D(price), sz_decimals, side="buy" if side == "buy" else "sell")

    assert result == D(expected)


def _sig_figs(value: Decimal) -> int:
    digits = value.normalize().as_tuple().digits
    return len(digits)


@given(
    st.decimals(min_value=D("0.0001"), max_value=D("500000"), places=8, allow_nan=False),
    st.integers(min_value=0, max_value=5),
    st.sampled_from(["buy", "sell"]),
)
def test_rounded_price_always_valid_and_safe(price: Decimal, sz_decimals: int, side: str) -> None:
    max_decimals = 6 - sz_decimals
    if price < D(1).scaleb(-max_decimals):
        return  # di bawah satu tick: ditolak, diuji terpisah
    result = round_price(price, sz_decimals, side="buy" if side == "buy" else "sell")

    exponent = int(result.normalize().as_tuple().exponent)
    assert -exponent <= max_decimals
    assert _sig_figs(result) <= 5 or exponent >= 0  # bilangan bulat boleh lebih dari 5
    assert (result >= price) if side == "sell" else (result <= price)


def test_price_below_one_tick_is_rejected() -> None:
    with pytest.raises(ValueError, match="price"):
        round_price(D("0.04"), 5, side="buy")  # BTC: 1 desimal, beli dibulatkan ke 0


def test_qty_floors_to_size_decimals() -> None:
    assert floor_qty(D("0.123456789"), 5) == D("0.12345")
    assert floor_qty(D("1170.9"), 0) == D("1170")
    assert floor_qty(D("0.000001"), 5) == D(0)


def test_cloid_is_deterministic_16_byte_hex() -> None:
    cloid = cloid_of(TAOS_CID)

    assert re.fullmatch(r"0x[0-9a-f]{32}", cloid)
    assert cloid == cloid_of(TAOS_CID)
    assert cloid != cloid_of("taos-1a2b3c-0123456789ab-s1")
    assert cloid != cloid_of("taos-1a2b3c-0123456789ab-e2")


def test_taos_cloid_decodes_back_to_client_order_id() -> None:
    for cid in (TAOS_CID, "taos-ffffff-abcdefabcdef-c99", "taos-000000-000000000000-t1"):
        assert client_id_of(cloid_of(cid)) == cid


def test_foreign_or_tampered_cloid_is_not_claimed() -> None:
    other = "manual-order-1"
    tampered = cloid_of(TAOS_CID)[:-1] + ("0" if cloid_of(TAOS_CID)[-1] != "0" else "1")

    assert re.fullmatch(r"0x[0-9a-f]{32}", cloid_of(other))
    assert client_id_of(cloid_of(other)) is None
    assert client_id_of(tampered) is None
    assert client_id_of("0xcc7b5c203d3e4f338cf11566d1e06d18") is None
    assert client_id_of(None) is None
    assert client_id_of("not-hex") is None


@pytest.mark.parametrize(
    ("raw", "ioc", "expected"),
    [
        ("open", False, "SUBMITTED"),
        ("filled", False, "FILLED"),
        ("canceled", False, "CANCELLED"),
        ("canceled", True, "EXPIRED"),  # IOC: sisa tak terisi kedaluwarsa
        ("scheduledCancel", False, "CANCELLED"),
        ("marginCanceled", False, "CANCELLED"),
        ("triggered", False, "SUBMITTED"),
        ("rejected", False, "VENUE_REJECTED"),
        ("perpMarginRejected", False, "VENUE_REJECTED"),
        ("iocCancelRejected", True, "VENUE_REJECTED"),
    ],
)
def test_order_status_mapping(raw: str, ioc: bool, expected: str) -> None:
    assert order_status(raw, ioc=ioc) == expected


def test_unknown_status_is_uncertain_not_healthy() -> None:
    with pytest.raises(VenueError) as info:
        order_status("somethingNew", ioc=False)
    assert info.value.transient


def test_clean_error_keeps_venue_message_and_drops_secrets() -> None:
    key = "0x" + "ab" * 32
    exc = Exception(
        f'hyperliquid {{"status":"err","response":"Insufficient margin to place order."}} {key}'
    )

    text = clean_error(exc, secrets=(key,))

    assert text == "Insufficient margin to place order."
    leaked = Exception(f"signing failed for key {key} at https://x/exchange")
    assert key not in clean_error(leaked, secrets=(key,))
    assert "ab" * 32 not in clean_error(Exception(f"raw {'ab' * 32}"), secrets=())
