"""Perakitan live per exchange (F6L-3): pabrik klien default dan sumber data testnet."""

from datetime import UTC, datetime

import ccxt

from taos.config.schema import VenueConfig
from taos.config.secrets import Secrets
from taos.live_hyperliquid import hyperliquid_source
from taos.live_runtime import default_client
from taos.venues.hyperliquid_setup import HL_TESTNET_URL
from tests.integration.venues.fake_hyperliquid import ACCOUNT, SECRET

HL = VenueConfig(type="ccxt", exchange="hyperliquid", market="perp", testnet=True)
BINANCE = VenueConfig(type="ccxt", exchange="binance", testnet=True)


def test_default_client_builds_the_client_of_the_configured_exchange() -> None:
    hl = Secrets({"HYPERLIQUID_ACCOUNT_ADDRESS": ACCOUNT, "HYPERLIQUID_API_WALLET_KEY": SECRET})
    binance = Secrets({"BINANCE_API_KEY": "k", "BINANCE_API_SECRET": "s"})

    assert isinstance(default_client(HL, hl), ccxt.hyperliquid)
    assert isinstance(default_client(BINANCE, binance), ccxt.binance)


def test_market_data_comes_from_the_testnet_info_endpoint() -> None:
    source = hyperliquid_source(HL, clock=lambda: datetime.now(UTC))

    assert source._base_url == HL_TESTNET_URL  # pyright: ignore[reportPrivateUsage]
