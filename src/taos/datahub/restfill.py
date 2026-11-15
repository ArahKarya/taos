"""Isi celah lewat REST klines (halaman 1000), hanya candle tertutup, dengan tempo jalur laju."""

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from taos.datahub.errors import DataIntegrityError
from taos.datahub.names import from_ms, to_ms
from taos.datahub.rows import Row, check_row, exact_decimal
from taos.domain.types import Candle

PAGE_LIMIT = 1000
MAX_PAGES = 4000  # 1m selama 100 bulan = ~4500 halaman; satu run tidak pernah sebanyak itu


class RestSource(Protocol):
    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...


def to_row(candle: Candle) -> Row:
    """Candle domain -> baris hub; desimal harus tepat 8 digit (tanpa pembulatan diam-diam)."""
    values = (exact_decimal(format(v, "f"), "candle") for v in
              (candle.open, candle.high, candle.low, candle.close, candle.volume))  # fmt: skip
    return check_row(Row(to_ms(candle.open_time), *values))


def fetch_range(  # noqa: PLR0913 - sumber, tempo, seri, rentang
    rest: RestSource,
    pace: Callable[[], None],
    symbol: str,
    timeframe: str,
    *,
    window: tuple[int, int],
    step: int,
) -> list[Row]:
    """Candle tertutup dengan `start <= open < end` (ms). Lubang asli bursa dilompati sendiri."""
    cursor, end = window
    rows: list[Row] = []
    for _ in range(MAX_PAGES):
        if cursor >= end:
            break
        pace()
        page = rest.candles(symbol, timeframe, since=from_ms(cursor), limit=PAGE_LIMIT)
        fresh = [c for c in page if cursor <= to_ms(c.open_time) < end]
        if not page or not fresh:
            break
        closed = [c for c in fresh if c.closed]
        rows.extend(to_row(c) for c in closed)
        if len(closed) < len(fresh):
            break  # sampai di candle yang masih berjalan
        cursor = to_ms(fresh[-1].open_time) + step
    else:
        raise DataIntegrityError("rest paging did not finish within the page cap")
    return rows
