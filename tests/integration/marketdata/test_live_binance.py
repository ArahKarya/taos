"""Smoke test ke REST publik Binance. Hanya jalan jika TAOS_LIVE_MARKET_TEST=1; dilewati di CI."""

import os
from decimal import Decimal

import pytest

from taos.marketdata.binance_public import BinancePublicSource

pytestmark = pytest.mark.skipif(
    os.environ.get("TAOS_LIVE_MARKET_TEST") != "1", reason="set TAOS_LIVE_MARKET_TEST=1"
)


def test_live_public_endpoints() -> None:
    source = BinancePublicSource()

    quote = source.quote("BTC/USDT")
    book = source.order_book("BTC/USDT", depth=5)
    candles = source.candles("BTC/USDT", "4h", limit=3)
    rules = source.market_rules("BTC/USDT")

    assert Decimal(0) < quote.bid <= quote.ask
    assert len(book.bids) == 5
    assert len(candles) == 3
    assert rules.tick_size > 0
