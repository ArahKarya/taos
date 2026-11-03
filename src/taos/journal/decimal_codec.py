"""Konversi `Decimal` <-> `TEXT` untuk kolom harga, qty, dan nilai uang.

`float` ditolak di kedua arah: satu nilai float yang lolos ke journal sudah cukup untuk membuat
PnL dan rekonsiliasi meleset tanpa jejak.
"""

from decimal import Decimal, InvalidOperation


def to_db(value: Decimal) -> str:
    """Serialisasi `Decimal` berhingga ke teks desimal tanpa notasi ilmiah."""
    if isinstance(value, float):
        raise TypeError("float is not allowed for financial values; use Decimal")
    if not isinstance(value, Decimal):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"expected Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError("financial values must be finite")
    # Format 'f' menjaga eksponen (presisi) dan menghindari '1E-8' yang sulit dibaca manusia.
    return format(value, "f")


def from_db(value: str) -> Decimal:
    """Parse teks desimal dari DB. Teks yang bukan desimal berhingga ditolak."""
    if isinstance(value, float):
        raise TypeError("float is not allowed for financial values; store TEXT")
    if not isinstance(value, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"expected str, got {type(value).__name__}")
    if value != value.strip():
        raise ValueError(f"invalid decimal text: {value!r}")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"invalid decimal text: {value!r}") from exc
    if not parsed.is_finite():
        raise ValueError(f"invalid decimal text (not finite): {value!r}")
    return parsed


def to_db_optional(value: Decimal | None) -> str | None:
    return None if value is None else to_db(value)


def from_db_optional(value: str | None) -> Decimal | None:
    return None if value is None else from_db(value)
