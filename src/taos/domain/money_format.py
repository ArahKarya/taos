"""Tampilan nilai uang per mata uang dasar; selalu dari `Decimal`, tidak pernah lewat float.

Rupiah tidak memakai pecahan dalam praktik dan angkanya besar (ekuitas 10,000,000, harga BTC
1,336,844,000), jadi IDR ditampilkan bulat dengan pemisah ribuan. Mata uang lain dibiarkan pada
format pemanggil masing-masing (tampilan USDT/USDC lama tidak berubah).
"""

from decimal import ROUND_HALF_EVEN, Decimal

WHOLE_UNIT_CURRENCIES = frozenset({"IDR"})
_ZERO = Decimal(0)
_ONE = Decimal(1)


def is_whole_unit(currency: str) -> bool:
    return currency.upper() in WHOLE_UNIT_CURRENCIES


def whole(value: Decimal) -> str:
    """`Decimal("10000000.4")` -> `10,000,000`."""
    rounded = value.quantize(_ONE, rounding=ROUND_HALF_EVEN)
    return format(rounded if rounded != 0 else _ZERO, ",f")  # tanpa "-0"


def grouped(value: Decimal) -> str:
    """Pemisah ribuan tanpa membulatkan pecahan: `1336844000` -> `1,336,844,000`; `0.0959` tetap."""
    normalized = value.normalize()
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 0:
        normalized = normalized.quantize(_ONE)
    return format(normalized if normalized != 0 else _ZERO, ",f")


def amount(value: Decimal, currency: str) -> str | None:
    """Teks IDR, atau None bila mata uang ini memakai format bawaan pemanggil."""
    return whole(value) if is_whole_unit(currency) else None


def signed_amount(value: Decimal, currency: str) -> str | None:
    text = amount(value, currency)
    if text is None:
        return None
    return f"+{text}" if value.quantize(_ONE, rounding=ROUND_HALF_EVEN) > 0 else text


def price_for(value: Decimal, symbol: str) -> str | None:
    """Harga simbol ber-quote IDR dengan pemisah ribuan; None untuk quote lain."""
    _base, _sep, quote = symbol.partition("/")
    return grouped(value) if is_whole_unit(quote.split(":")[0]) else None
