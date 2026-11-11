"""Format angka dashboard dari `Decimal` ke teks; tidak pernah lewat float."""

from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal

from taos.oms.journal import WIB

_CENT = Decimal("0.01")
_MILLI_CENT = Decimal("0.0001")


def money(value: Decimal) -> str:
    """Nilai uang dalam mata uang dasar: dua desimal."""
    return format(value.quantize(_CENT, rounding=ROUND_HALF_EVEN), "f")


def usd_small(value: Decimal) -> str:
    """Biaya LLM: sering di bawah satu sen, jadi empat desimal."""
    return format(value.quantize(_MILLI_CENT, rounding=ROUND_HALF_EVEN), "f")


def signed(value: Decimal) -> str:
    text = money(value)
    return f"+{text}" if value > 0 else text


def num(value: Decimal | None) -> str:
    """Harga atau qty apa adanya (tanpa notasi eksponen)."""
    if value is None:
        return "-"
    normalized = value.normalize()
    return format(normalized if normalized != 0 else Decimal(0), "f")


def pct(value: Decimal) -> str:
    return money(value)


def wib(value: str | None) -> str:
    """Waktu ISO UTC journal sebagai WIB; teks yang tidak bisa diparse ditampilkan apa adanya."""
    if not value:
        return "-"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    return (moment + WIB).strftime("%Y-%m-%d %H:%M:%S WIB")
