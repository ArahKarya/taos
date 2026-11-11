"""#115: backtest profil perps mengambil data dari Hyperliquid, spot tetap dari Binance."""

from taos.config.schema import TaosConfig
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.hyperliquid_public import HyperliquidPublicSource
from taos.runtime import public_source


def _config(market: str) -> TaosConfig:
    return TaosConfig.model_validate({
        "base_currency": "USDC" if market == "perp" else "USDT",
        "venues": {"paper": {"type": "paper", "market": market}},
    })  # fmt: skip


def test_perp_profile_uses_hyperliquid_history() -> None:
    assert isinstance(public_source(_config("perp")), HyperliquidPublicSource)


def test_spot_profile_keeps_binance_history() -> None:
    assert isinstance(public_source(_config("spot")), BinancePublicSource)
