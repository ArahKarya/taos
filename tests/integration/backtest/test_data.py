"""Pengisian cache DuckDB untuk backtest: hanya rentang yang kurang yang diminta ke sumber."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest.data import load_history
from taos.domain.types import Candle
from taos.marketdata.cache import MarketCache
from taos.marketdata.source import MarketDataError

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)


class HistorySource:
    """Meniru klines Binance: `since` = open_time pertama, maksimal `limit` candle per halaman."""

    venue = "binance"

    def __init__(self, count: int, *, now: datetime | None = None) -> None:
        self.rows = [
            Candle("binance", "BTC/USDT", "1h", T0 + HOUR * i, D(100 + i), D(101 + i), D(99 + i),
                   D(100 + i), D(1))
            for i in range(count)
        ]  # fmt: skip
        self.now = now
        self.calls: list[tuple[datetime | None, int]] = []
        self.fail = False

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        del symbol, timeframe
        self.calls.append((since, limit))
        if self.fail:
            raise MarketDataError("boom", transient=True)
        rows = [c for c in self.rows if since is None or c.open_time >= since][:limit]
        if self.now is not None:  # candle yang belum tutup dikembalikan dengan closed=False
            rows = [replace(c, closed=c.open_time + HOUR <= self.now) for c in rows]
        return rows


@pytest.fixture
def cache(tmp_path: Path):  # type: ignore[no-untyped-def]
    opened = MarketCache.open(tmp_path / "market.duckdb")
    yield opened
    opened.close()


def test_fills_missing_range_in_pages_and_caches_it(cache: MarketCache) -> None:
    source = HistorySource(2500)

    rows = load_history(cache, source, "BTC/USDT", "1h", start=T0, end=T0 + HOUR * 2500)

    assert len(rows) == 2500
    assert rows[0].open_time == T0
    assert [r.open_time for r in rows] == sorted(r.open_time for r in rows)
    assert len(source.calls) == 3  # 1000 per halaman
    assert cache.missing_ranges("binance", "BTC/USDT", "1h", T0, T0 + HOUR * 2500) == []


def test_cached_history_is_not_requested_again(cache: MarketCache) -> None:
    source = HistorySource(100)
    load_history(cache, source, "BTC/USDT", "1h", start=T0, end=T0 + HOUR * 50)
    source.calls.clear()

    rows = load_history(cache, source, "BTC/USDT", "1h", start=T0 + HOUR * 10, end=T0 + HOUR * 80)

    assert len(rows) == 70
    assert [since for since, _ in source.calls] == [T0 + HOUR * 50]


def test_unclosed_candles_are_never_cached(cache: MarketCache) -> None:
    now = T0 + HOUR * 10 + timedelta(minutes=5)
    source = HistorySource(11, now=now)

    rows = load_history(cache, source, "BTC/USDT", "1h", start=T0, end=T0 + HOUR * 11)

    assert len(rows) == 10
    assert all(r.closed for r in rows)


def test_source_without_more_data_stops_the_fill(cache: MarketCache) -> None:
    source = HistorySource(5)

    rows = load_history(cache, source, "BTC/USDT", "1h", start=T0, end=T0 + HOUR * 20)

    assert len(rows) == 5
    assert len(source.calls) <= 2


def test_source_error_is_reported(cache: MarketCache) -> None:
    source = HistorySource(5)
    source.fail = True

    with pytest.raises(MarketDataError):
        load_history(cache, source, "BTC/USDT", "1h", start=T0, end=T0 + HOUR * 5)


def test_unaligned_start_still_uses_the_cache(cache: MarketCache) -> None:
    source = HistorySource(50)
    load_history(cache, source, "BTC/USDT", "1h", start=T0, end=T0 + HOUR * 40)
    source.calls.clear()

    rows = load_history(
        cache, source, "BTC/USDT", "1h", start=T0 + timedelta(minutes=30), end=T0 + HOUR * 40
    )

    assert source.calls == []
    assert rows[0].open_time == T0 + HOUR  # candle 00:00 dibuka sebelum start
