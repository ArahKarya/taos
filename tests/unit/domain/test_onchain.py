from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from taos.domain.onchain import (
    NATIVE_SOL_MINT,
    Token,
    base58_decode,
    from_units,
    is_mint,
    to_units,
)

D = Decimal
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def test_known_mints_are_32_bytes() -> None:
    assert len(base58_decode(NATIVE_SOL_MINT)) == 32
    assert is_mint(USDC_MINT)
    assert base58_decode("1112") == b"\x00\x00\x00\x01"


@pytest.mark.parametrize("text", ["", "0OIl", "abc", USDC_MINT + "1", "So1111"])
def test_invalid_mints(text: str) -> None:
    assert not is_mint(text)


def test_to_units_floors_and_is_exact() -> None:
    assert to_units(D("1.2345678919"), 9) == 1_234_567_891
    assert to_units(D("0.0000000009"), 9) == 0
    assert to_units(D("123456789.123456"), 6) == 123_456_789_123_456
    assert from_units(1, 9) == D("0.000000001")
    assert from_units(83_301_817, 6) == D("83.301817")


def test_to_units_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="negative"):
        to_units(D("-1"), 6)
    with pytest.raises(ValueError, match="decimals"):
        to_units(D(1), 19)
    with pytest.raises(TypeError):
        to_units(1.5, 6)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="units"):
        from_units(-1, 6)


@given(st.integers(min_value=0, max_value=10**30), st.integers(min_value=0, max_value=18))
def test_round_trip_is_exact(units: int, decimals: int) -> None:
    assert to_units(from_units(units, decimals), decimals) == units


def test_token_validates_mint_and_decimals() -> None:
    token = Token("SOL", NATIVE_SOL_MINT, 9, "SOL/USDT")
    assert token.step == D("0.000000001")
    assert token.to_units(D("0.5")) == 500_000_000
    with pytest.raises(ValueError, match="base58"):
        Token("BAD", "not-a-mint", 6)
    with pytest.raises(ValueError, match="decimals"):
        Token("BAD", USDC_MINT, 19)
