"""Skema sinyal baru (bollinger_reversion, donchian_breakout, macd_cross), sizing `vol_target`, dan
komponen funding pada `regime`."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from taos.skills.schema import (
    BollingerReversion,
    DonchianBreakout,
    MacdCross,
    Regime,
    StrategySpec,
    VolTarget,
)

BASE: dict[str, object] = {
    "name": "demo",
    "description": "d",
    "version": "1.0.0",
    "signals": [{"type": "breakout", "lookback": 20}],
    "stop": {"type": "pct_stop", "pct": "2"},
    "sizing": {"type": "fixed_pct", "pct": "1"},
    "symbols": ["BTC/USDT"],
    "timeframe": "1h",
    "schedule": "0 * * * *",
}


def spec(**changes: object) -> StrategySpec:
    return StrategySpec.model_validate({**BASE, **changes})


def test_new_signals_parse_with_defaults() -> None:
    parsed = spec(
        signals=[
            {"type": "bollinger_reversion"},
            {"type": "donchian_breakout", "entry_lookback": 20, "exit_lookback": 10},
            {"type": "macd_cross"},
        ]
    )

    boll, don, macd = parsed.signals
    assert isinstance(boll, BollingerReversion)
    assert (boll.period, boll.std_mult, boll.exit) == (20, Decimal(2), "middle")
    assert isinstance(don, DonchianBreakout)
    assert (don.entry_lookback, don.exit_lookback) == (20, 10)
    assert isinstance(macd, MacdCross)
    assert (macd.fast, macd.slow, macd.signal, macd.zero_filter) == (12, 26, 9, "none")


@pytest.mark.parametrize(
    ("signal", "fragment"),
    [
        ({"type": "macd_cross", "fast": 26, "slow": 12}, "fast < slow"),
        ({"type": "donchian_breakout", "entry_lookback": 10, "exit_lookback": 20}, "exit_lookback"),
        ({"type": "bollinger_reversion", "std_mult": 2.0}, "float"),
        ({"type": "bollinger_reversion", "std_mult": 0}, "greater than 0"),
        ({"type": "bollinger_reversion", "exit": "nowhere"}, "exit"),
        ({"type": "macd_cross", "zero_filter": "maybe"}, "zero_filter"),
        ({"type": "macd_cross", "bogus": 1}, "bogus"),
    ],
)
def test_new_signal_parameters_are_validated(signal: dict[str, object], fragment: str) -> None:
    with pytest.raises(ValidationError, match=fragment):
        spec(signals=[signal])


def test_lookback_covers_new_signals_and_sizing() -> None:
    assert spec(signals=[{"type": "macd_cross", "fast": 3, "slow": 10, "signal": 4}]).lookback >= 14
    assert spec(signals=[{"type": "bollinger_reversion", "period": 30}]).lookback >= 31
    donchian = {"type": "donchian_breakout", "entry_lookback": 55, "exit_lookback": 20}
    assert spec(signals=[donchian]).lookback >= 56
    vol = {"type": "vol_target", "target_pct": "1", "period": 60, "max_pct": "10"}
    assert spec(sizing=vol).lookback >= 62


def test_vol_target_sizing_requires_a_cap() -> None:
    with pytest.raises(ValidationError, match="max_pct"):
        spec(sizing={"type": "vol_target", "target_pct": "1"})
    parsed = spec(sizing={"type": "vol_target", "target_pct": "0.5", "max_pct": "10"})
    assert isinstance(parsed.sizing, VolTarget)
    assert (parsed.sizing.method, parsed.sizing.period) == ("atr", 14)


@pytest.mark.parametrize("pct", ["0", "101", "-1"])
def test_vol_target_cap_is_bounded(pct: str) -> None:
    with pytest.raises(ValidationError):
        spec(sizing={"type": "vol_target", "target_pct": "1", "max_pct": pct})


def test_regime_funding_component() -> None:
    regime = Regime.model_validate({"type": "regime", "funding_max_pct_hour": "0.01"})
    assert regime.funding_max_pct_hour == Decimal("0.01")
    with pytest.raises(ValidationError, match="float"):
        Regime.model_validate({"type": "regime", "funding_max_pct_hour": 0.01})
    with pytest.raises(ValidationError):
        Regime.model_validate({"type": "regime", "funding_max_pct_hour": "0"})


def test_only_funding_regime_is_enough_for_a_regime() -> None:
    parsed = spec(
        signals=[
            {"type": "breakout", "lookback": 20},
            {"type": "regime", "funding_max_pct_hour": "0.01"},
        ]
    )
    assert isinstance(parsed.signals[1], Regime)
