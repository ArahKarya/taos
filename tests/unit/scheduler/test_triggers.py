"""Pemicu monitor deterministik (FR-SCH-03): funding, saldo, PnL posisi, spread."""

from collections.abc import Mapping
from decimal import Decimal

import pytest

from taos.config.automation_schema import MonitorConfig
from taos.config.schema import TaosConfig
from taos.scheduler.triggers import (
    Reading,
    balance_crossing,
    level_crossings,
    move_crossings,
    pnl_pct,
)

D = Decimal


def _monitor(**kw: object) -> MonitorConfig:
    return MonitorConfig.model_validate({"name": "m", "symbols": ["BTC/USDC"], **kw})


def test_funding_fires_on_the_absolute_hourly_rate() -> None:
    monitor = _monitor(funding_abs_gte="0.01")
    below = Reading(funding={"BTC/USDC": D("-0.009")})
    above = Reading(funding={"BTC/USDC": D("-0.0125")})

    assert level_crossings(monitor, below) == []
    [crossing] = level_crossings(monitor, above)
    assert crossing.key == "funding:BTC/USDC"
    assert "-0.0125%/h" in crossing.text
    assert "0.01%/h" in crossing.text


def test_spread_and_pnl_levels() -> None:
    monitor = _monitor(spread_pct_gte="0.5", position_pnl_pct_lte="-5", position_pnl_pct_gte="10")
    reading = Reading(spreads={"BTC/USDC": D("0.6")}, pnl={"BTC/USDC": D("-5")})

    keys = [c.key for c in level_crossings(monitor, reading)]

    assert keys == ["spread:BTC/USDC", "pnl_lte:BTC/USDC"]
    up = level_crossings(monitor, Reading(pnl={"BTC/USDC": D("10.5")}))
    assert [c.key for c in up] == ["pnl_gte:BTC/USDC"]
    assert "+10.50%" in up[0].text


def test_disabled_triggers_never_fire() -> None:
    monitor = _monitor()
    reading = Reading(
        spreads={"BTC/USDC": D(9)}, pnl={"BTC/USDC": D(-90)}, funding={"BTC/USDC": D(1)}
    )

    assert level_crossings(monitor, reading) == []
    assert balance_crossing(monitor, D(100), D(1), "USDC") == []


def test_balance_drop_is_measured_from_the_baseline() -> None:
    monitor = _monitor(balance_drop_pct="10")

    assert balance_crossing(monitor, D(100), D("90.5"), "USDT") == []
    assert balance_crossing(monitor, D(100), D(120), "USDT") == []
    assert balance_crossing(monitor, None, D(1), "USDT") == []
    assert balance_crossing(monitor, D(0), D(0), "USDT") == []  # baseline nol: tidak dibagi
    [crossing] = balance_crossing(monitor, D(100), D(90), "USDT")
    assert crossing.text == "free USDT balance 100 → 90 (-10.00%, threshold 10%)"


def test_move_is_optional() -> None:
    off = _monitor(move_pct=None, spread_pct_gte="1")

    assert move_crossings(off, {"BTC/USDC": D(100)}, {"BTC/USDC": D(50)}) == []
    [move] = move_crossings(_monitor(), {"BTC/USDC": D(100)}, {"BTC/USDC": D(97)})
    assert "BTC/USDC 100 → 97 (-3.00%" in move.text


@pytest.mark.parametrize(
    ("qty", "entry", "mid", "expected"),
    [("1", "100", "110", "10"), ("-2", "100", "110", "-10"), ("0.5", "200", "190", "-5")],
)
def test_pnl_pct_follows_the_position_side(qty: str, entry: str, mid: str, expected: str) -> None:
    assert pnl_pct(D(qty), D(entry), D(mid)) == D(expected)


def test_no_float_in_trigger_texts() -> None:
    monitor = _monitor(funding_abs_gte="0.0001")
    [crossing] = level_crossings(monitor, Reading(funding={"BTC/USDC": D("0.000125")}))

    assert "e-" not in crossing.text  # Decimal ditulis polos, bukan notasi ilmiah float
    assert "0.000125%/h" in crossing.text


# --- validasi config ---------------------------------------------------------------------------

SPOT = {"venues": {"paper": {"type": "paper"}}}
PERP = {"venues": {"paper": {"type": "paper", "market": "perp"}}, "base_currency": "USDC"}


def _config(base: Mapping[str, object], **monitor: object) -> TaosConfig:
    entry = {"name": "m", "symbols": ["BTC/USDC"], **monitor}
    return TaosConfig.model_validate({**base, "scheduler": {"monitors": [entry]}})


def test_funding_on_a_spot_venue_is_a_config_error() -> None:
    with pytest.raises(ValueError, match="funding_abs_gte needs a perp venue"):
        _config(SPOT, funding_abs_gte="0.01")
    assert _config(PERP, funding_abs_gte="0.01").scheduler.monitors[0].funding_abs_gte == D("0.01")


def test_funding_on_a_spot_live_venue_is_a_config_error() -> None:
    live = {
        "mode": "shadow",
        "venues": {
            "paper": {"type": "paper", "market": "perp"},
            "binance": {"type": "ccxt", "exchange": "binance"},
        },
    }
    with pytest.raises(ValueError, match="funding_abs_gte needs a perp venue"):
        _config(live, funding_abs_gte="0.01")


def test_pnl_band_must_be_ordered() -> None:
    with pytest.raises(ValueError, match="position_pnl_pct_lte"):
        _monitor(position_pnl_pct_lte="5", position_pnl_pct_gte="1")


def test_monitor_needs_at_least_one_trigger() -> None:
    with pytest.raises(ValueError, match="at least one trigger"):
        _monitor(move_pct=None)


def test_cooldown_must_be_a_duration() -> None:
    with pytest.raises(ValueError, match="cooldown"):
        _monitor(cooldown="soon")
    assert _monitor(cooldown="30m").cooldown == "30m"


def test_float_thresholds_are_refused() -> None:
    with pytest.raises(ValueError, match="float"):
        _monitor(spread_pct_gte=0.5)
