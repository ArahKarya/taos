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


def test_base_url_override_covers_every_endpoint() -> None:
    config = VenueConfig(type="ccxt", exchange="binance", base_url="https://mirror.example.com")
    api = build_client(config, SECRETS).urls["api"]  # type: ignore[attr-defined]
    # Host spot (api, sapi, v1) diganti; host futures/opsi (dapi, fapi, eapi) tidak dipakai TAOS.
    assert not [
        k for k, v in api.items() if isinstance(v, str) and v.startswith("https://api.binance.com")
    ]
    assert api["sapi"].startswith("https://mirror.example.com")


def test_testnet_with_base_url_is_rejected() -> None:
    import pytest  # noqa: PLC0415
    from pydantic import ValidationError  # noqa: PLC0415

    with pytest.raises(ValidationError, match="cannot be combined"):
        VenueConfig(type="ccxt", exchange="binance", testnet=True, base_url="https://x.example")
