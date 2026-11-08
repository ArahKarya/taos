"""Perakitan klien CCXT Binance tanpa jaringan: testnet, base URL, verbose mati."""

from taos.config.schema import VenueConfig
from taos.config.secrets import Secrets
from taos.venues.binance_setup import build_client

SECRETS = Secrets({"BINANCE_API_KEY": "key", "BINANCE_API_SECRET": "secret"})


def test_testnet_client_points_at_the_testnet() -> None:
    client = build_client(VenueConfig(type="ccxt", exchange="binance", testnet=True), SECRETS)
    assert "testnet.binance.vision" in str(client.urls["api"]["public"])  # type: ignore[attr-defined]
    assert client.verbose is False  # type: ignore[attr-defined]


def test_base_url_override() -> None:
    config = VenueConfig(type="ccxt", exchange="binance", base_url="https://api-gcp.binance.com")
    client = build_client(config, SECRETS)
    assert client.urls["api"]["private"] == "https://api-gcp.binance.com/api/v3"  # type: ignore[attr-defined]


def test_live_client_uses_the_main_api_and_time_sync() -> None:
    client = build_client(VenueConfig(type="ccxt", exchange="binance"), SECRETS)
    assert "api.binance.com" in str(client.urls["api"]["public"])  # type: ignore[attr-defined]
    assert client.options["adjustForTimeDifference"] is True  # type: ignore[attr-defined]
