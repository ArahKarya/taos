"""Biaya panggilan LLM dalam `Decimal` dari harga per juta token (`llm.pricing`)."""

from decimal import Decimal

from taos.config.schema import ModelPrice
from taos.llm.types import Usage

_MILLION = Decimal(1_000_000)


def cost_of(usage: Usage, price: ModelPrice | None) -> tuple[Decimal, bool]:
    """Kembalikan (biaya USD, sudah-dihargai). Tanpa harga: biaya 0 dan `False`."""
    if price is None:
        return Decimal(0), False
    # Token cache tanpa harga khusus dihitung dengan harga input: lebih mahal dari kenyataan,
    # jadi budget tidak pernah terlampaui diam-diam.
    cache_read = (
        price.cache_read_per_mtok if price.cache_read_per_mtok is not None else price.input_per_mtok
    )
    cache_write = (
        price.cache_write_per_mtok
        if price.cache_write_per_mtok is not None
        else price.input_per_mtok
    )
    total = (
        usage.input_tokens * price.input_per_mtok
        + usage.output_tokens * price.output_per_mtok
        + usage.cache_read_tokens * cache_read
        + usage.cache_write_tokens * cache_write
    ) / _MILLION
    return total, True
