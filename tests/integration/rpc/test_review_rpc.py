"""RPC `trade_review` dan `regime`: tanpa lock order-flow, dengan cache (L1, M1 review keamanan)."""

import sqlite3
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from taos.config.profile import init_profile
from taos.domain.types import Candle
from taos.rpc.handlers import DaemonControl
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.test_operator import FakeSource
from tests.unit.review.seed import add_trade


class CountingSource(FakeSource):
    def __init__(self) -> None:
        super().__init__()
        self.candle_calls = 0

    def candles(
        self, symbol: str, timeframe: str, since: object = None, limit: int = 500
    ) -> list[Candle]:
        self.candle_calls += 1
        return super().candles(symbol, timeframe, since, limit)


@pytest.fixture
def source() -> CountingSource:
    return CountingSource()


@pytest.fixture
def runtime(source: CountingSource) -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT, ETH/USDT]\n",
        encoding="utf-8",
    )
    built = build_paper_runtime("demo", source=source, with_cache=False)
    yield built
    built.close()


def test_trade_review_does_not_wait_for_the_order_flow_lock(runtime: TradingRuntime) -> None:
    add_trade(runtime.oms.journal.connection)
    control = DaemonControl(runtime)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with runtime.oms.lock:
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    try:
        started = time.monotonic()
        result: dict[str, Any] = control.trade_review({})
        assert time.monotonic() - started < 1.0
        assert result["count"] == 1
    finally:
        release.set()
        holder.join(5)


def test_trade_review_connection_cannot_write(runtime: TradingRuntime) -> None:
    from taos.review.trades import open_readonly  # noqa: PLC0415

    with (
        open_readonly(runtime.paths.trades_db) as conn,
        pytest.raises(sqlite3.OperationalError, match=r"readonly|read-only"),
    ):
        conn.execute("DELETE FROM trades")


def test_regime_is_cached_across_calls(runtime: TradingRuntime, source: CountingSource) -> None:
    control = DaemonControl(runtime)
    first = control.regime({"timeframe": "1h"})
    second = control.regime({"timeframe": "1h"})
    assert first == second
    assert source.candle_calls >= 2  # satu per simbol allowlist (+ ATR milik runtime)
    before = source.candle_calls
    control.regime({"timeframe": "1h"})
    assert source.candle_calls == before


def test_regime_rejects_non_string_timeframe(runtime: TradingRuntime) -> None:
    with pytest.raises(ValueError, match="timeframe"):
        DaemonControl(runtime).regime({"timeframe": 5})
