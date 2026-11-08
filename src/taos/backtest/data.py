"""Data historis backtest dari cache DuckDB; rentang yang kurang diambil dari sumber dulu (F2-9).

Hanya candle yang sudah tutup yang masuk cache, jadi data yang tersimpan tidak pernah berubah dan
backtest yang diulang membaca data yang sama persis.
"""

from datetime import UTC, datetime, timedelta
from typing import Protocol

from taos.domain.types import Candle
from taos.marketdata.cache import MarketCache
from taos.marketdata.source import timeframe_delta

PAGE_LIMIT = 1000  # batas klines Binance per permintaan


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
) -> tuple[Candle, ...]:
    """Candle tertutup dengan `start <= open_time < end`, urut waktu. MarketDataError diteruskan."""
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
    while cursor < end:
        page = source.candles(symbol, timeframe, since=cursor, limit=PAGE_LIMIT)
        wanted = [c for c in page if c.open_time < end]
        cache.upsert(wanted)
        if not wanted or not all(c.closed for c in wanted):
            return  # sumber kehabisan data atau sampai di candle yang masih berjalan
        following = wanted[-1].open_time + span
        if following <= cursor:
            return
        cursor = following
