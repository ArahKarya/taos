from decimal import Decimal

import pytest
from pydantic import ValidationError

from taos.skills.schema import StrategySpec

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


@pytest.mark.parametrize(
    ("signal", "fragment"),
    [
        ({"type": "ema_cross", "fast": 50, "slow": 20}, "fast < slow"),
        ({"type": "rsi_reversion", "low": 80, "high": 20}, "low < high"),
    ],
)
def test_signal_parameters_are_ordered(signal: dict[str, object], fragment: str) -> None:
    with pytest.raises(ValidationError, match=fragment):
        spec(signals=[signal])


def test_lookback_covers_every_block() -> None:
    combined = spec(
        signals=[{"type": "rsi_reversion", "period": 30}, {"type": "breakout", "lookback": 10}],
        stop={"type": "atr_stop", "period": 40, "mult": "2"},
    )

    assert combined.lookback == 44  # atr 40 + 2, lalu +2 cadangan
    assert spec().lookback == 23


def test_defaults_are_safe() -> None:
    parsed = spec()

    assert (parsed.status, parsed.decision_mode, parsed.created_by) == (
        "draft",
        "script",
        "operator",
    )
    assert parsed.risk_overrides == {}


def test_overrides_must_be_positive_decimals() -> None:
    with pytest.raises(ValidationError):
        spec(risk_overrides={"max_order_pct": "-1"})
    assert spec(risk_overrides={"max_order_pct": "1.5"}).risk_overrides == {
        "max_order_pct": Decimal("1.5")
    }
