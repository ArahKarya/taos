from decimal import Decimal

from taos.config.schema import ModelPrice
from taos.llm.pricing import cost_of
from taos.llm.types import Usage


def test_cost_uses_decimal_per_million_tokens() -> None:
    price = ModelPrice(input_per_mtok=Decimal("3"), output_per_mtok=Decimal("15"))

    cost, priced = cost_of(Usage(input_tokens=1_000_000, output_tokens=200_000), price)

    assert priced is True
    assert cost == Decimal("6")
    assert isinstance(cost, Decimal)


def test_small_usage_keeps_precision() -> None:
    price = ModelPrice(input_per_mtok=Decimal("3"), output_per_mtok=Decimal("15"))

    cost, _ = cost_of(Usage(input_tokens=1, output_tokens=1), price)

    assert cost == Decimal("0.000018")


def test_cache_tokens_default_to_input_price() -> None:
    price = ModelPrice(input_per_mtok=Decimal("2"), output_per_mtok=Decimal("0"))

    cost, _ = cost_of(Usage(cache_read_tokens=1_000_000, cache_write_tokens=500_000), price)

    assert cost == Decimal("3")


def test_explicit_cache_prices() -> None:
    price = ModelPrice(
        input_per_mtok=Decimal("3"),
        output_per_mtok=Decimal("15"),
        cache_read_per_mtok=Decimal("0.3"),
        cache_write_per_mtok=Decimal("3.75"),
    )

    cost, _ = cost_of(Usage(cache_read_tokens=1_000_000, cache_write_tokens=1_000_000), price)

    assert cost == Decimal("4.05")


def test_unpriced_model_costs_zero_and_is_flagged() -> None:
    cost, priced = cost_of(Usage(input_tokens=10, output_tokens=10), None)

    assert cost == Decimal(0)
    assert priced is False
