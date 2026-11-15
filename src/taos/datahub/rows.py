"""Satu baris candle di hub (waktu = ms epoch integer, harga = Decimal) dan validasinya.

Skala penyimpanan: harga `DECIMAL(18,8)`, volume `DECIMAL(38,8)`. Binance spot menyebut maksimal 8
desimal; nilai dengan desimal lebih ditolak, tidak dibulatkan diam-diam.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from taos.datahub.errors import DataIntegrityError

SCALE = Decimal("1E-8")
MAX_PRICE = Decimal(10) ** 10  # DECIMAL(18,8): 10 digit di depan koma


@dataclass(frozen=True)
class Row:
    open_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


def exact_decimal(text: str, what: str) -> Decimal:
    """Desimal berhingga dengan <= 8 desimal; selain itu `DataIntegrityError`."""
    try:
        value = Decimal(text.strip())
        if not value.is_finite() or value != value.quantize(SCALE):
            raise DataIntegrityError(f"{what} is not an exact 8-decimal number")
    except InvalidOperation:
        raise DataIntegrityError(f"{what} is not a decimal") from None
    return value


def check_row(row: Row) -> Row:
    prices = (row.open, row.high, row.low, row.close)
    if any(not 0 < p < MAX_PRICE for p in prices) or row.volume < 0:
        raise DataIntegrityError("price must be positive and volume non-negative")
    if row.high < max(row.open, row.close, row.low) or row.low > min(row.open, row.close):
        raise DataIntegrityError("candle high/low inconsistent with open/close")
    return row


def check_series(rows: Sequence[Row], step: int, window: tuple[int, int] | None = None) -> None:
    """Urut naik tegas (tanpa duplikat), sejajar grid `step`, di dalam `window` bila ada."""
    previous: int | None = None
    for row in rows:
        if row.open_ms % step != 0:
            raise DataIntegrityError("candle open time is not on the timeframe grid")
        if previous is not None and row.open_ms <= previous:
            raise DataIntegrityError("candles are not strictly increasing (duplicate or unsorted)")
        if window is not None and not window[0] <= row.open_ms < window[1]:
            raise DataIntegrityError("candle open time is outside the expected period")
        previous = row.open_ms
