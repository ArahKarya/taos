"""U1 (B58): metode RPC baca-saja `market` dan `candles` untuk dashboard tanpa internet."""

import shutil
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.domain.types import Candle, PriceQuote
from taos.marketdata.cache import MarketCache
from taos.rpc.client import RemoteError, call
from taos.rpc.handlers import daemon_handlers
from taos.rpc.server import RpcServer, socket_path
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.test_operator import FakeSource

D = Decimal
SYMBOL = "BTC/USDT"


@pytest.fixture(autouse=True)
def _short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    monkeypatch.setenv("TAOS_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


class _CountingSource(FakeSource):
    def __init__(self) -> None:
        super().__init__()
        self.candle_calls = 0

    def candles(
        self, symbol: str, timeframe: str, since: object = None, limit: int = 500
    ) -> list[Candle]:
        self.candle_calls += 1
        return super().candles(symbol, timeframe, since, limit)


def _profile() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    return paths


@pytest.fixture
def daemon() -> Iterator[tuple[ProfilePaths, TradingRuntime, _CountingSource]]:
    paths = _profile()
    source = _CountingSource()
    runtime = build_paper_runtime("demo", source=source, with_cache=False)
    runtime.cache = MarketCache.in_memory()
    server = RpcServer(socket_path(paths), daemon_handlers(runtime))
    server.start()
    yield paths, runtime, source
    server.stop()
    runtime.close()


def _hour(offset: int) -> datetime:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    return now - timedelta(hours=offset)


def _candle(offset: int, close: str, *, closed: bool = True) -> Candle:
    return Candle("binance", SYMBOL, "1h", _hour(offset), D(99), D(110), D(98), D(close), D(3),
                  closed)  # fmt: skip


def test_market_returns_transport_and_decimal_string_quotes(daemon: Any) -> None:
    paths, runtime, _source = daemon
    now = datetime.now(UTC)
    runtime.feed.set(PriceQuote("binance", SYMBOL, D("99.5"), D("100.5"), D(100), now, now))

    result = call(socket_path(paths), "market")

    assert result["transport"] == {"agent": "rest", "guardian": "rest"}
    assert result["venue"] == runtime.venue.name
    quote = next(q for q in result["quotes"] if q["symbol"] == SYMBOL)
    assert quote["bid"] == "99.5"
    assert isinstance(quote["ask"], str)
    assert quote["received_ts"].startswith(str(now.year))


def test_candles_come_from_cache_only_without_exchange_requests(daemon: Any) -> None:
    paths, runtime, source = daemon
    runtime.cache.upsert([_candle(3, "100"), _candle(2, "101"), _candle(1, "102.5")])
    before = source.candle_calls

    result = call(socket_path(paths), "candles", {"symbol": SYMBOL, "timeframe": "1h", "limit": 2})

    assert source.candle_calls == before  # tidak ada permintaan ke bursa demi UI
    assert [c["close"] for c in result["candles"]] == ["101", "102.5"]
    assert result["timeframe"] == "1h"
    assert result["venue"] == "binance"


def test_candles_page_backwards_with_end(daemon: Any) -> None:
    """Q1 (B64): signifikansi live membaca cache lebih dari 1000 candle, mundur per halaman."""
    paths, runtime, _source = daemon
    runtime.cache.upsert(
        [_candle(4, "100"), _candle(3, "101"), _candle(2, "102"), _candle(1, "103")]
    )

    params = {"symbol": SYMBOL, "timeframe": "1h", "limit": 2, "end": _hour(2).isoformat()}
    result = call(socket_path(paths), "candles", params)

    assert [c["close"] for c in result["candles"]] == ["100", "101"]
    future = {**params, "end": (datetime.now(UTC) + timedelta(days=1)).isoformat()}
    assert [c["close"] for c in call(socket_path(paths), "candles", future)["candles"]] == [
        "102", "103",
    ]  # fmt: skip


def test_candles_validate_params(daemon: Any) -> None:
    paths, _runtime, _source = daemon
    path = socket_path(paths)

    with pytest.raises(RemoteError, match="end"):
        call(path, "candles", {"symbol": SYMBOL, "timeframe": "1h", "end": "2026-11-11T05:00"})
    with pytest.raises(RemoteError, match="end"):
        call(path, "candles", {"symbol": SYMBOL, "timeframe": "1h", "end": 5})

    with pytest.raises(RemoteError, match="timeframe"):
        call(path, "candles", {"symbol": SYMBOL, "timeframe": "7m"})
    with pytest.raises(RemoteError, match="limit"):
        call(path, "candles", {"symbol": SYMBOL, "timeframe": "1h", "limit": 5000})
    with pytest.raises(RemoteError, match="symbol"):
        call(path, "candles", {"timeframe": "1h"})


def test_candles_without_cache_is_a_clear_error() -> None:
    paths = _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    server = RpcServer(socket_path(paths), daemon_handlers(runtime))
    server.start()
    try:
        with pytest.raises(RemoteError, match="candle cache"):
            call(socket_path(paths), "candles", {"symbol": SYMBOL, "timeframe": "1h"})
    finally:
        server.stop()
        runtime.close()
