from decimal import Decimal

import pytest

from taos.journal.decimal_codec import from_db, from_db_optional, to_db, to_db_optional


@pytest.mark.parametrize(
    "value",
    [
        "0.00000001",
        "123456789.123456789",
        "0",
        "-42.5",
        "1.20",
        "99999999999999999999.000000000000000001",
    ],
)
def test_round_trip_preserves_value_exactly(value: str) -> None:
    original = Decimal(value)

    restored = from_db(to_db(original))

    assert restored == original
    assert restored.as_tuple() == original.as_tuple()


def test_to_db_never_uses_scientific_notation() -> None:
    assert to_db(Decimal("1E-8")) == "0.00000001"
    assert to_db(Decimal("1E+3")) == "1000"


def test_to_db_rejects_float() -> None:
    with pytest.raises(TypeError, match="float"):
        to_db(0.1)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("value", [1, "1.5", True, None])
def test_to_db_rejects_non_decimal(value: object) -> None:
    with pytest.raises(TypeError):
        to_db(value)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "sNaN"])
def test_to_db_rejects_non_finite(value: str) -> None:
    with pytest.raises(ValueError, match="finite"):
        to_db(Decimal(value))


def test_from_db_rejects_float() -> None:
    with pytest.raises(TypeError, match="float"):
        from_db(0.1)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("value", [1, b"1.5", None])
def test_from_db_rejects_non_str(value: object) -> None:
    with pytest.raises(TypeError):
        from_db(value)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("value", ["", "abc", "1,5", "NaN", "inf", " 1"])
def test_from_db_rejects_invalid_text(value: str) -> None:
    with pytest.raises(ValueError, match="decimal"):
        from_db(value)


def test_optional_helpers_pass_none_through() -> None:
    assert to_db_optional(None) is None
    assert from_db_optional(None) is None
    assert from_db_optional(to_db_optional(Decimal("2.5"))) == Decimal("2.5")
