from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.domain.types import Candle
from taos.marketdata.cache import MarketCache

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)
H4 = timedelta(hours=4)


def _candle(i: int, close: str = "100.123456789012345678") -> Candle:
    return Candle("binance", "BTC/USDT", "4h", T0 + i * H4, D(100), D(200), D(50), D(close), D(1))


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[MarketCache]:
    opened = MarketCache.open(tmp_path / "market.duckdb")
    yield opened
    opened.close()


def test_round_trip_preserves_decimal_precision(cache: MarketCache) -> None:
    cache.upsert([_candle(0)])

    (stored,) = cache.candles("binance", "BTC/USDT", "4h", T0, T0 + H4)

    assert stored.close == D("100.123456789012345678")
    assert isinstance(stored.close, Decimal)
    assert stored.open_time == T0


def test_upsert_is_idempotent_and_replaces(cache: MarketCache) -> None:
    cache.upsert([_candle(0), _candle(1)])
    cache.upsert([_candle(0), _candle(1)])
    cache.upsert([_candle(1, close="150")])

    stored = cache.candles("binance", "BTC/USDT", "4h", T0, T0 + 10 * H4)

    assert len(stored) == 2
    assert stored[1].close == D(150)


def test_range_is_half_open_and_sorted(cache: MarketCache) -> None:
    cache.upsert([_candle(i) for i in (3, 1, 2, 0)])

    stored = cache.candles("binance", "BTC/USDT", "4h", T0 + H4, T0 + 3 * H4)

    assert [c.open_time for c in stored] == [T0 + H4, T0 + 2 * H4]


def test_missing_ranges(cache: MarketCache) -> None:
    cache.upsert([_candle(i) for i in (0, 1, 4, 5)])

    gaps = cache.missing_ranges("binance", "BTC/USDT", "4h", T0, T0 + 8 * H4)

    assert gaps == [(T0 + 2 * H4, T0 + 4 * H4), (T0 + 6 * H4, T0 + 8 * H4)]


def test_missing_ranges_when_empty(cache: MarketCache) -> None:
    assert cache.missing_ranges("binance", "BTC/USDT", "4h", T0, T0 + 2 * H4) == [(T0, T0 + 2 * H4)]


def test_parquet_round_trip(cache: MarketCache, tmp_path: Path) -> None:
    cache.upsert([_candle(i) for i in range(3)])
    target = tmp_path / "btc.parquet"

    cache.export_parquet(target, "binance", "BTC/USDT", "4h")
    other = MarketCache.open(tmp_path / "other.duckdb")
    try:
        assert other.import_parquet(target) == 3
        assert other.candles("binance", "BTC/USDT", "4h", T0, T0 + 3 * H4) == cache.candles(
            "binance", "BTC/USDT", "4h", T0, T0 + 3 * H4
        )
    finally:
        other.close()


def test_read_only_open(tmp_path: Path) -> None:
    path = tmp_path / "market.duckdb"
    writer = MarketCache.open(path)
    writer.upsert([_candle(0)])
    writer.close()

    reader = MarketCache.open(path, read_only=True)
    try:
        assert len(reader.candles("binance", "BTC/USDT", "4h", T0, T0 + H4)) == 1
        with pytest.raises(Exception, match="read-only"):
            reader.upsert([_candle(1)])
    finally:
        reader.close()


def test_open_candles_are_not_cached(cache: MarketCache) -> None:
    open_candle = Candle(
        "binance", "BTC/USDT", "4h", T0, D(1), D(1), D(1), D(1), D(1), closed=False
    )

    assert cache.upsert([open_candle]) == 0
    assert cache.candles("binance", "BTC/USDT", "4h", T0, T0 + H4) == []
