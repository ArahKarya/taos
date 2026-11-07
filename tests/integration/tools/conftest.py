import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.domain.types import Candle, OrderBook, PriceQuote
from taos.llm.types import ToolCall
from taos.tools.builtin.trading import TRADING_TOOLSETS, register_trading_tools
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.dispatch import Dispatcher, ToolResult
from taos.tools.registry import ToolRegistry
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal


@dataclass
class Reader:
    stack: Stack
    candles_by_tf: dict[str, list[Candle]] = field(default_factory=dict[str, list[Candle]])

    def quote(self, symbol: str) -> PriceQuote | None:
        return self.stack.market.quotes.get(symbol)

    def book(self, symbol: str) -> OrderBook | None:
        return self.stack.market.books.get(symbol)

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        del symbol
        return self.candles_by_tf.get(timeframe, [])[-limit:]


@dataclass
class Harness:
    stack: Stack
    reader: Reader
    registry: ToolRegistry
    dispatcher: Dispatcher
    calls: int = 0

    def call(self, name: str, /, **args: Any) -> ToolResult:
        self.calls += 1
        return self.dispatcher.dispatch(ToolCall(id=f"c{self.calls}", name=name, arguments=args))

    def data(self, name: str, /, **args: Any) -> Any:
        result = self.call(name, **args)
        assert result.ok, result.content
        return json.loads(result.content)["data"]

    def error(self, name: str, /, **args: Any) -> str:
        result = self.call(name, **args)
        assert not result.ok, result.content
        return result.content


def make_candles(stack: Stack, count: int = 30, start: str = "100") -> list[Candle]:
    base = stack.clock() - timedelta(hours=count)
    rows: list[Candle] = []
    for i in range(count):
        close = D(start) + D(i) / 10
        rows.append(
            Candle("paper", SYMBOL, "1h", base + timedelta(hours=i), close - D("0.05"),
                   close + D("0.5"), close - D("0.5"), close, D(10), closed=True)
        )  # fmt: skip
    return rows


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    stack = make_stack(tmp_path)
    reader = Reader(stack)
    registry = ToolRegistry()
    ctx = TradingContext(oms=stack.oms, market=reader, venue="paper", symbols=(SYMBOL,),
                         clock=stack.clock)  # fmt: skip
    register_trading_tools(registry, ctx)
    dispatcher = Dispatcher(registry.view(TRADING_TOOLSETS))
    yield Harness(stack, reader, registry, dispatcher)
    stack.conn.close()
