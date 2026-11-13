"""`taos report`: baseline buy & hold memakai sumber publik yang sama dengan profil.

Regresi: profil perps Hyperliquid (`BTC/USDC:USDC`) dulu diarahkan ke API publik Binance, yang
menolak simbol itu (HTTP 400 "Illegal characters"), sehingga baseline selalu n/a.
"""

from taos.config.schema import TaosConfig
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.hyperliquid_public import HyperliquidPublicSource
from taos.report import _baseline_source  # pyright: ignore[reportPrivateUsage]
from taos.runtime import public_source


def _config(venue: dict[str, object], symbols: list[str]) -> TaosConfig:
    return TaosConfig.model_validate(
        {"base_currency": "USDC", "venues": {"paper": venue},
         "risk": {"allowlist": {"paper": symbols}, "max_leverage": 3}}
    )  # fmt: skip


def test_perps_profile_baseline_uses_hyperliquid_like_the_runtime() -> None:
    config = _config({"type": "paper", "exchange": "hyperliquid", "market": "perp"},
                     ["BTC/USDC:USDC"])  # fmt: skip

    source = _baseline_source(config)

    assert isinstance(source, HyperliquidPublicSource)
    assert type(source) is type(public_source(config))
    assert source.venue == public_source(config).venue


def test_perps_baseline_respects_the_marketdata_mirror() -> None:
    config = TaosConfig.model_validate(
        {"base_currency": "USDC", "marketdata": {"base_url": "https://hl-mirror.example.org"},
         "venues": {"paper": {"type": "paper", "exchange": "hyperliquid", "market": "perp"}},
         "risk": {"allowlist": {"paper": ["BTC/USDC:USDC"]}, "max_leverage": 3}}
    )  # fmt: skip

    source = _baseline_source(config)

    assert isinstance(source, HyperliquidPublicSource)
    assert source.base_url == public_source(config).base_url  # type: ignore[attr-defined]


def test_spot_profile_baseline_is_unchanged() -> None:
    config = TaosConfig.model_validate({"venues": {"paper": {"type": "paper"}}})

    assert isinstance(_baseline_source(config), BinancePublicSource)
