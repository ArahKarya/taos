"""Himpunan simbol/timeframe hub dari config: hanya venue spot-Binance, bawaan aman."""

from pathlib import Path

import pytest

from taos.config.schema import TaosConfig
from taos.datahub.targets import DEFAULT_TARGET, Target, targets_for_config, targets_for_home


def _config(data: dict[str, object]) -> TaosConfig:
    return TaosConfig.model_validate(data)


TESTNET = {
    "venues": {
        "binance": {"type": "ccxt", "exchange": "binance", "testnet": True},
        "paper": {"type": "paper", "exchange": "binance"},
    },
    "risk": {"allowlist": {"binance": ["BTC/USDT"], "paper": ["BTC/USDT"]}},
}


def test_testnet_profile_yields_the_real_market_series_once() -> None:
    found = targets_for_config(_config(TESTNET))
    assert found == (Target("binance", "BTC/USDT", ("1m", "15m", "1h", "4h", "1d")),)


def test_perp_and_foreign_exchange_venues_are_excluded() -> None:
    config = _config(
        {
            "venues": {
                "hyperliquid": {"type": "ccxt", "exchange": "hyperliquid", "market": "perp"},
                "indodax": {"type": "ccxt", "exchange": "indodax"},
            },
            "base_currency": "IDR",
            "risk": {"allowlist": {"hyperliquid": ["BTC/USDC:USDC"], "indodax": ["BTC/IDR"]}},
        }
    )
    assert targets_for_config(config) == ()


def test_default_paper_venue_without_exchange_counts_as_binance() -> None:
    config = _config({"risk": {"allowlist": {"paper": ["ETH/USDT"]}}})
    assert targets_for_config(config) == (
        Target("binance", "ETH/USDT", targets_for_config(config)[0].timeframes),
    )


def test_config_drives_timeframes_and_extra_symbols() -> None:
    data = {**TESTNET, "datahub": {"timeframes": ["1h", "1d"], "extra_symbols": ["ETH/USDT"]}}
    found = targets_for_config(_config(data))
    assert [(t.symbol, t.timeframes) for t in found] == [
        ("BTC/USDT", ("1h", "1d")),
        ("ETH/USDT", ("1h", "1d")),
    ]


def test_invalid_hub_config_is_rejected_by_the_schema() -> None:
    for bad in (
        {"timeframes": ["2m"]},
        {"timeframes": []},
        {"extra_symbols": ["btc/usdt"]},
        {"timeframes": ["1h", "1h"]},
        {"surprise": 1},
    ):
        with pytest.raises(
            ValueError, match=r"datahub|timeframes|extra_symbols|surprise|Extra|String|Input"
        ):
            _config({"datahub": bad})


def test_targets_for_home_unions_profiles_and_skips_broken_ones(tmp_path: Path) -> None:
    profiles = tmp_path / "profiles"
    for name, text in {
        "a": "risk:\n  allowlist:\n    paper: [BTC/USDT]\n",
        "b": "risk:\n  allowlist:\n    paper: [ETH/USDT, BTC/USDT]\n",
        "broken": "risk: [not a mapping\n",
    }.items():
        (profiles / name).mkdir(parents=True)
        (profiles / name / "config.yaml").write_text(text)
    (profiles / "no-config").mkdir()
    found = targets_for_home(tmp_path)
    assert [t.symbol for t in found] == ["BTC/USDT", "ETH/USDT"]


def test_targets_for_home_falls_back_to_the_safe_default(tmp_path: Path) -> None:
    assert targets_for_home(tmp_path) == (DEFAULT_TARGET,)
    assert DEFAULT_TARGET.symbol == "BTC/USDT"
    assert DEFAULT_TARGET.source == "binance"
