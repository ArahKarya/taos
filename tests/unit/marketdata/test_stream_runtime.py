"""Perakitan feed agent + guardian menurut `marketdata.transport` (B51) dan validasinya."""

import logging
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from taos.config.schema import MarketDataConfig, TaosConfig, VenueConfig
from taos.config.validate import validate_combinations
from taos.domain.types import PriceQuote
from taos.marketdata.feed import PriceFeed
from taos.marketdata.stream_codecs import (
    BINANCE_STREAM_URL,
    BINANCE_TESTNET_STREAM_URL,
    HL_STREAM_URL,
)
from taos.marketdata.stream_feed import StreamingPriceFeed
from taos.runtime_feeds import build_feeds

T0 = datetime(2026, 11, 11, tzinfo=UTC)


class Source:
    def __init__(self, venue: str) -> None:
        self.venue = venue

    def quote(self, symbol: str) -> PriceQuote:  # pragma: no cover - feed tidak dijalankan
        raise AssertionError("no network in this test")


def _config(**marketdata: object) -> TaosConfig:
    return TaosConfig.model_validate({"marketdata": marketdata})


def _url(feed: PriceFeed) -> str:
    assert isinstance(feed, StreamingPriceFeed)
    return feed.client.url


def test_default_transport_is_rest() -> None:
    config = TaosConfig()
    assert config.marketdata.transport == "rest"
    feed, guardian = build_feeds(config, VenueConfig(type="paper"), Source("binance"), ["BTC/USDT"],
                                 clock=lambda: T0)  # fmt: skip
    assert type(feed) is PriceFeed
    assert type(guardian) is PriceFeed
    assert feed is not guardian


def test_websocket_gives_agent_and_guardian_separate_streams() -> None:
    config = _config(transport="websocket")
    feed, guardian = build_feeds(config, VenueConfig(type="paper"), Source("binance"), ["BTC/USDT"],
                                 clock=lambda: T0)  # fmt: skip
    assert isinstance(feed, StreamingPriceFeed)
    assert isinstance(guardian, StreamingPriceFeed)
    assert feed.client is not guardian.client
    assert _url(feed).startswith(BINANCE_STREAM_URL + "/stream?streams=btcusdt@bookTicker")
    assert _url(guardian) == _url(feed)
    assert guardian.poll_interval_s == 1
    assert feed.poll_interval_s == config.marketdata.poll_interval_s


def test_websocket_testnet_and_override_urls() -> None:
    testnet = VenueConfig(type="ccxt", exchange="binance", testnet=True)
    feed, _ = build_feeds(_config(transport="websocket"), testnet, Source("binance"),
                          ["BTC/USDT"], clock=lambda: T0)  # fmt: skip
    assert _url(feed).startswith(BINANCE_TESTNET_STREAM_URL + "/stream?")
    custom = _config(transport="websocket", stream_urls={"hyperliquid": "wss://mirror.test/ws"})
    feed, _ = build_feeds(custom, VenueConfig(type="paper", market="perp"), Source("hyperliquid"),
                          ["BTC/USDC:USDC"], clock=lambda: T0)  # fmt: skip
    assert _url(feed) == "wss://mirror.test/ws"
    feed, _ = build_feeds(_config(transport="websocket"), VenueConfig(type="paper", market="perp"),
                          Source("hyperliquid"), ["BTC/USDC:USDC"], clock=lambda: T0)  # fmt: skip
    assert _url(feed) == HL_STREAM_URL


@pytest.mark.parametrize("venue", ["bybit", "okx", "indodax", "dex"])
def test_exchange_without_stream_stays_rest_with_log(
    venue: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "taos.runtime")
    paper = VenueConfig(type="paper")
    config = _config(transport="websocket")
    feed, guardian = build_feeds(config, paper, Source(venue), ["BTC/USDT"], clock=lambda: T0)
    assert type(feed) is PriceFeed
    assert type(guardian) is PriceFeed
    assert f"no websocket stream for '{venue}'" in caplog.text


def test_no_symbols_stays_rest() -> None:
    paper = VenueConfig(type="paper")
    feed, _ = build_feeds(_config(transport="websocket"), paper, Source("binance"), [],
                          clock=lambda: T0)  # fmt: skip
    assert type(feed) is PriceFeed


@pytest.mark.parametrize(
    "fields",
    [
        {"transport": "ws"},
        {"stream_urls": {"binance": "ws://plain.test"}},
        {"stream_urls": {"bybit": "wss://x.test"}},
        {"stream_stale_after_s": 0},
        {"stream_stale_after_s": 61},
    ],
)
def test_invalid_stream_config_is_rejected(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        MarketDataConfig.model_validate(fields)


def test_stream_staleness_must_be_below_risk_and_guardian_limits() -> None:
    config = TaosConfig.model_validate(
        {"marketdata": {"transport": "websocket", "stream_stale_after_s": 10}}
    )
    fields = {issue.field for issue in validate_combinations(config)}
    assert "marketdata.stream_stale_after_s" in fields
    rest = TaosConfig.model_validate({"marketdata": {"stream_stale_after_s": 10}})
    assert validate_combinations(rest) == []  # REST: nilai stream tidak dipakai
