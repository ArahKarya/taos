"""Perakitan feed agent + guardian menurut `marketdata.transport` (B51) dan validasinya."""

import logging
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from taos.config.schema import MarketDataConfig, TaosConfig, VenueConfig
from taos.config.validate import validate_combinations
from taos.domain.types import PriceQuote
from taos.live_hyperliquid import hyperliquid_source
from taos.live_runtime import MAIN_DATA_URL, TESTNET_DATA_URL
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.feed import PriceFeed
from taos.marketdata.stream_codecs import (
    BINANCE_STREAM_URL,
    BINANCE_TESTNET_STREAM_URL,
    HL_STREAM_URL,
    HL_TESTNET_STREAM_URL,
)
from taos.marketdata.stream_feed import StreamingPriceFeed
from taos.runtime import public_source
from taos.runtime_feeds import build_feeds

T0 = datetime(2026, 11, 11, tzinfo=UTC)
BINANCE = "https://data-api.binance.vision"
HYPERLIQUID = "https://api.hyperliquid.xyz"


class Source:
    def __init__(self, venue: str, base_url: str | None = BINANCE) -> None:
        self.venue = venue
        self.base_url = base_url

    def quote(self, symbol: str) -> PriceQuote:  # pragma: no cover - feed tidak dijalankan
        raise AssertionError("no network in this test")


def _config(**marketdata: object) -> TaosConfig:
    return TaosConfig.model_validate({"marketdata": marketdata})


WS = _config(transport="websocket")


def _url(feed: PriceFeed) -> str:
    assert isinstance(feed, StreamingPriceFeed)
    return feed.client.url


def test_default_transport_is_rest() -> None:
    config = TaosConfig()
    assert config.marketdata.transport == "rest"
    feed, guardian = build_feeds(config, Source("binance"), ["BTC/USDT"], clock=lambda: T0)
    assert type(feed) is PriceFeed
    assert type(guardian) is PriceFeed
    assert feed is not guardian


def test_websocket_gives_agent_and_guardian_separate_streams() -> None:
    feed, guardian = build_feeds(WS, Source("binance"), ["BTC/USDT"], clock=lambda: T0)
    assert isinstance(feed, StreamingPriceFeed)
    assert isinstance(guardian, StreamingPriceFeed)
    assert feed.client is not guardian.client
    assert _url(feed).startswith(BINANCE_STREAM_URL + "/stream?streams=btcusdt@bookTicker")
    assert _url(guardian) == _url(feed)
    assert guardian.poll_interval_s == 1
    assert feed.poll_interval_s == WS.marketdata.poll_interval_s


def test_stream_network_always_matches_the_rest_source() -> None:
    # M2: stream dipilih dari base URL sumber REST yang benar-benar dipakai; tidak ada flag
    # terpisah sehingga testnet stream + mainnet REST (atau sebaliknya) mustahil.
    pairs = [
        (Source("binance", MAIN_DATA_URL), BINANCE_STREAM_URL),
        (Source("binance", TESTNET_DATA_URL), BINANCE_TESTNET_STREAM_URL),
        (BinancePublicSource(base_url=TESTNET_DATA_URL), BINANCE_TESTNET_STREAM_URL),
        (Source("hyperliquid", HYPERLIQUID), HL_STREAM_URL),
        (
            hyperliquid_source(
                VenueConfig(type="ccxt", exchange="hyperliquid", testnet=True), clock=lambda: T0
            ),
            HL_TESTNET_STREAM_URL,
        ),
    ]
    for source, stream in pairs:
        symbol = "BTC/USDT" if source.venue == "binance" else "BTC/USDC:USDC"
        feed, guardian = build_feeds(WS, source, [symbol], clock=lambda: T0)
        assert _url(feed).startswith(stream), (source.base_url, _url(feed))
        assert _url(guardian).startswith(stream)


def test_paper_venue_flagged_testnet_still_uses_the_mainnet_pair() -> None:
    # Paper membaca REST mainnet walau venue bertanda testnet: stream ikut mainnet.
    config = TaosConfig.model_validate(
        {"marketdata": {"transport": "websocket"},
         "venues": {"paper": {"type": "paper", "testnet": True}}}
    )  # fmt: skip
    source = public_source(config, clock=lambda: T0)
    feed, _ = build_feeds(config, source, ["BTC/USDT"], clock=lambda: T0)
    assert _url(feed).startswith(BINANCE_STREAM_URL + "/stream?")


def test_unknown_rest_mirror_stays_rest_unless_stream_url_is_given(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, "taos.runtime")
    mirror = Source("binance", "https://mirror.example")
    feed, guardian = build_feeds(WS, mirror, ["BTC/USDT"], clock=lambda: T0)
    assert type(feed) is PriceFeed
    assert type(guardian) is PriceFeed
    assert "no websocket stream for 'binance'" in caplog.text
    custom = _config(transport="websocket", stream_urls={"binance": "wss://mirror.test"})
    feed, _ = build_feeds(custom, mirror, ["BTC/USDT"], clock=lambda: T0)
    assert _url(feed).startswith("wss://mirror.test/stream?")


@pytest.mark.parametrize("venue", ["bybit", "okx", "indodax", "dex"])
def test_exchange_without_stream_stays_rest_with_log(
    venue: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "taos.runtime")
    feed, guardian = build_feeds(WS, Source(venue), ["BTC/USDT"], clock=lambda: T0)
    assert type(feed) is PriceFeed
    assert type(guardian) is PriceFeed
    assert f"no websocket stream for '{venue}'" in caplog.text


def test_duplicate_stream_keys_stay_rest_with_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, "taos.runtime")
    feed, _ = build_feeds(WS, Source("binance"), ["BTC/USDT", "btc/usdt"], clock=lambda: T0)
    assert type(feed) is PriceFeed
    assert "same stream" in caplog.text


def test_no_symbols_stays_rest() -> None:
    feed, _ = build_feeds(WS, Source("binance"), [], clock=lambda: T0)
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


def _issues(stream: int, poll: int, price_age: int, attach: int) -> set[str]:
    config = TaosConfig.model_validate({
        "marketdata": {"transport": "websocket", "stream_stale_after_s": stream,
                       "poll_interval_s": poll},
        "risk": {"max_price_age_s": price_age, "stop_attach_timeout_s": attach},
    })  # fmt: skip
    return {i.field for i in validate_combinations(config)}


def test_stream_fallback_latency_must_fit_risk_and_guardian_limits() -> None:
    # M1: basi stream + jeda poll REST + margin harus < batas basi risk dan guardian.
    field = "marketdata.stream_stale_after_s"
    assert field not in _issues(5, 2, 10, 10)  # bawaan: 5 + 2 + 2 < 10, guardian 5 + 1 + 2 < 10
    assert field in _issues(5, 3, 10, 10)  # agent: 5 + 3 + 2 = 10, tidak < 10
    assert field not in _issues(5, 3, 11, 10)
    assert field in _issues(7, 1, 30, 10)  # guardian poll 1 s: 7 + 1 + 2 = 10
    assert field not in _issues(10, 1, 30, 30)
    rest = TaosConfig.model_validate({"marketdata": {"stream_stale_after_s": 10}})
    assert validate_combinations(rest) == []  # REST: nilai stream tidak dipakai


def test_fallback_latency_error_message_is_actionable() -> None:
    config = TaosConfig.model_validate(
        {"marketdata": {"transport": "websocket", "stream_stale_after_s": 9}}
    )
    [issue] = [i for i in validate_combinations(config) if i.field.startswith("marketdata.")]
    assert "poll_interval_s" in issue.reason
    assert "max_price_age_s" in issue.reason
    assert "stop_attach_timeout_s" in issue.reason
