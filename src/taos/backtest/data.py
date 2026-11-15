"""Data historis backtest dari cache DuckDB; rentang yang kurang diambil dari sumber dulu (F2-9).

Hanya candle yang sudah tutup yang masuk cache, jadi data yang tersimpan tidak pernah berubah dan
backtest yang diulang membaca data yang sama persis.
"""

import functools
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Protocol

from taos.domain.types import Candle
from taos.marketdata.cache import MarketCache
from taos.marketdata.dex_budget import RateLane
from taos.marketdata.source import timeframe_delta

PAGE_LIMIT = 1000  # batas klines Binance per permintaan
# U3 review M4: job backtest dari web memaksa tempo halaman API publik lewat env (anak proses),
# agar IP Pi tidak kena batas laju/ban bursa. CLI tanpa env: tanpa tempo (perilaku lama).
PACE_ENV = "TAOS_BACKTEST_PAGES_PER_S"
MAX_PAGES_ENV = "TAOS_BACKTEST_MAX_PAGES"


class HistoryLimitError(ValueError):
    """Riwayat yang diminta melebihi batas halaman job web."""


@functools.cache
def page_lane() -> RateLane | None:
    """Jalur laju halaman dari env (1..10 halaman per detik), atau None tanpa tempo."""
    raw = os.environ.get(PACE_ENV)
    if raw is None or not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= 10:
        return None
    return RateLane(int(raw), 1.0, time.monotonic, time.sleep, provider="history")


def max_pages() -> int | None:
    raw = os.environ.get(MAX_PAGES_ENV)
    return int(raw) if raw is not None and raw.isascii() and raw.isdigit() else None


class HistoryHub(Protocol):
    """Riwayat lokal (Data Hub): candle tertutup bila menutupi rentang, selain itu None."""

    def slice(
        self, venue: str, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...] | None: ...


class HistorySource(Protocol):
    venue: str

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...


def load_history(  # noqa: PLR0913 - satu seri: sumber, cache, dan rentangnya
    cache: MarketCache,
    source: HistorySource,
    symbol: str,
    timeframe: str,
    *,
    start: datetime,
    end: datetime,
    hub: HistoryHub | None = None,
) -> tuple[Candle, ...]:
    """Candle tertutup dengan `start <= open_time < end`, urut waktu. MarketDataError diteruskan.

    Data Hub dipakai lebih dulu bila menutupi rentang (tanpa jaringan); selain itu jalur lama.
    """
    if hub is not None:
        local = hub.slice(source.venue, symbol, timeframe, start, end)
        if local is not None:
            return local
    # Grid cache sejajar dengan open candle; start yang tidak sejajar tidak akan pernah cocok.
    aligned = _floor(start, timeframe_delta(timeframe))
    for gap_start, gap_end in cache.missing_ranges(source.venue, symbol, timeframe, aligned, end):
        _fill(cache, source, symbol, timeframe, (gap_start, gap_end))
    return tuple(cache.candles(source.venue, symbol, timeframe, start, end))


def _floor(moment: datetime, span: timedelta) -> datetime:
    epoch = datetime.fromtimestamp(0, tz=UTC)
    return epoch + (moment - epoch) // span * span


def _fill(
    cache: MarketCache,
    source: HistorySource,
    symbol: str,
    timeframe: str,
    window: tuple[datetime, datetime],
) -> None:
    span = timeframe_delta(timeframe)
    cursor, end = window
    lane, cap, pages = page_lane(), max_pages(), 0
    while cursor < end:
        if cap is not None and pages >= cap:
            raise HistoryLimitError(f"history needs more than {cap} API pages; shorten the period")
        if lane is not None:
            lane.acquire(blocking=True)
        pages += 1
        page = source.candles(symbol, timeframe, since=cursor, limit=PAGE_LIMIT)
        wanted = [c for c in page if c.open_time < end]
        cache.upsert(wanted)
        if not wanted or not all(c.closed for c in wanted):
            return  # sumber kehabisan data atau sampai di candle yang masih berjalan
        following = wanted[-1].open_time + span
        if following <= cursor:
            return
        cursor = following
