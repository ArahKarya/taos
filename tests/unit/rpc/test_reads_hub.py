"""RPC `candles`: cache dilengkapi Data Hub (parquet lokal) tanpa jaringan."""

import socket
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from taos.datahub.names import Month, from_ms, hub_root, to_ms
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
from taos.domain.types import Candle
from taos.marketdata.cache import MarketCache
from taos.rpc import reads
from tests.network_guard import NetworkAccessError

NOW = datetime(2026, 11, 11, 5, 30, tzinfo=UTC)
TOP = NOW.replace(minute=0)  # candle 05:00 masih berjalan; yang terakhir tertutup open 04:00
HOUR = timedelta(hours=1)
D = Decimal


MAINNET = "https://data-api.binance.vision"
TESTNET = "https://testnet.binance.vision"


def _runtime(cache: MarketCache, base_url: str | None = MAINNET) -> Any:
    market = SimpleNamespace(source_venue="binance", source_base_url=base_url)
    return SimpleNamespace(cache=cache, market=market)


def _hub(count: int) -> None:
    """`count` candle 1h tertutup yang berakhir di open 04:00."""
    rows: dict[Month, list[Row]] = {}
    for i in range(count):
        moment = TOP - HOUR * (count - i)
        row = Row(to_ms(moment), D(100), D(102), D(99), D(101), D(5))
        rows.setdefault(Month.of(moment), []).append(row)
    for month, items in rows.items():
        HubStore(hub_root()).write_month("binance", "BTC/USDT", "1h", month, items, seal=None)


@pytest.fixture
def cache() -> MarketCache:
    return MarketCache.in_memory()


def _call(cache: MarketCache, *, base_url: str | None = MAINNET, **extra: object) -> dict[str, Any]:
    params: dict[str, object] = {"symbol": "BTC/USDT", "timeframe": "1h", "limit": 50, **extra}
    return cast("dict[str, Any]", reads.candles(_runtime(cache, base_url), params, lambda: NOW))


def _cache_rows(cache: MarketCache, count: int, close: str) -> None:
    cache.upsert(
        Candle(
            "binance",
            "BTC/USDT",
            "1h",
            TOP - HOUR * (count - i),
            D(100),
            D(600),
            D(99),
            D(close),
            D(5),
        )
        for i in range(count)
    )


def test_empty_cache_is_filled_from_the_hub(cache: MarketCache) -> None:
    _hub(120)
    out = _call(cache)
    assert out["source"] == "hub"
    assert len(out["candles"]) == 50
    assert out["candles"][-1]["open_time"] == TOP - HOUR
    assert all(c["close"] == D(101) for c in out["candles"])


def test_cache_wins_over_hub_for_the_same_candle_and_hub_fills_older_ones(
    cache: MarketCache,
) -> None:
    _hub(120)
    _cache_rows(cache, 10, "555")
    out = _call(cache)
    assert out["source"] == "cache+hub"
    assert len(out["candles"]) == 50
    assert out["candles"][-1]["close"] == D(555)
    assert out["candles"][0]["close"] == D(101)


def test_full_cache_does_not_touch_the_hub(
    cache: MarketCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache_rows(cache, 60, "555")

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("hub must not be read")

    monkeypatch.setattr(reads.HubStore, "read_rows", boom)
    assert _call(cache)["source"] == "cache"


def test_no_hub_data_keeps_the_old_behaviour(cache: MarketCache) -> None:
    out = _call(cache)
    assert out["source"] == "cache"
    assert out["candles"] == []


def test_hub_read_never_opens_a_socket(cache: MarketCache, monkeypatch: pytest.MonkeyPatch) -> None:
    _hub(60)

    def deny(*_a: object, **_k: object) -> None:
        raise NetworkAccessError("network is not allowed")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    assert _call(cache)["source"] == "hub"


def test_unsafe_symbol_or_venue_never_reaches_the_hub(cache: MarketCache) -> None:
    _hub(60)
    assert _call(cache, venue="../etc")["candles"] == []
    assert _call(cache, symbol="../../x")["candles"] == []


def test_corrupt_hub_file_falls_back_to_the_cache(cache: MarketCache) -> None:
    _hub(60)
    month = Month.of(from_ms(to_ms(NOW)))
    HubStore(hub_root()).month_path("binance", "BTC/USDT", "1h", month).write_bytes(b"junk")
    assert _call(cache)["source"] == "cache"


def test_testnet_cache_is_never_mixed_with_real_market_hub_data(cache: MarketCache) -> None:
    """Review: satu seri tak boleh mencampur testnet dan mainnet. Cache testnet menang utuh."""
    _hub(120)
    _cache_rows(cache, 10, "555")
    out = _call(cache, base_url=TESTNET)
    assert out["source"] == "cache"
    assert len(out["candles"]) == 10
    assert all(c["close"] == D(555) for c in out["candles"])


def test_testnet_with_an_empty_cache_shows_the_hub_series_alone_and_labelled(
    cache: MarketCache,
) -> None:
    _hub(120)
    out = _call(cache, base_url=TESTNET)
    assert out["source"] == "hub"
    assert all(c["close"] == D(101) for c in out["candles"])


@pytest.mark.parametrize(
    "base_url", [None, "https://evil.example", "http://data-api.binance.vision"]
)
def test_unknown_source_is_treated_as_not_real_market(
    cache: MarketCache, base_url: str | None
) -> None:
    _hub(120)
    _cache_rows(cache, 10, "555")
    assert _call(cache, base_url=base_url)["source"] == "cache"
