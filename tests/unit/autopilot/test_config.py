"""A1 §1 (B66): blok `autopilot:` + klasifikasi pelonggaran di lapisan setelan U4a."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from taos.config.loader import ConfigError, parse_config
from taos.config.schema import TaosConfig
from taos.config.validate import validate_combinations
from taos.settings.fields import BY_PATH, bounds, spec_for
from taos.settings.patch import Change, classify, plan
from taos.settings.yamltext import load_raw
from taos.webactions.settings_schema import U4_SPECS

LIVE = """mode: live_micro
venues:
  binance: {type: ccxt, exchange: binance, testnet: true}
risk:
  allowlist:
    binance: [BTC/USDT]
autopilot:
  enabled: false
"""


def test_defaults_are_off_and_match_the_contract() -> None:
    autopilot = TaosConfig().autopilot

    assert autopilot.enabled is False
    assert (autopilot.interval_minutes, autopilot.max_active) == (360, 3)
    assert (autopilot.max_actions_per_day, autopilot.max_backtests_per_day) == (5, 6)
    assert autopilot.cooldown_hours == 24
    assert autopilot.stop_on_daily_loss_pct == Decimal(2)
    assert autopilot.stop_on_drawdown_pct == Decimal(6)


@pytest.mark.parametrize(
    ("key", "value"),
    [("interval_minutes", 4), ("interval_minutes", 1441), ("max_active", 0), ("max_active", 6),
     ("max_actions_per_day", 21), ("max_backtests_per_day", -1), ("cooldown_hours", 0),
     ("cooldown_hours", 169), ("stop_on_daily_loss_pct", 0), ("unknown", 1)],
)  # fmt: skip
def test_bounds_are_enforced(key: str, value: object) -> None:
    with pytest.raises(ValidationError):
        TaosConfig.model_validate({"autopilot": {key: value}})


def test_float_percentages_are_refused() -> None:
    with pytest.raises(ValidationError):
        TaosConfig.model_validate({"autopilot": {"stop_on_drawdown_pct": 1.5}})


def test_stop_limits_must_stay_below_the_risk_limits_when_enabled() -> None:
    config = TaosConfig.model_validate({
        "risk": {"daily_loss_pct": "2", "max_drawdown_pct": "6"},
        "autopilot": {"enabled": True},
    })  # fmt: skip

    fields = {i.field for i in validate_combinations(config)}

    assert fields == {"autopilot.stop_on_daily_loss_pct", "autopilot.stop_on_drawdown_pct"}


def test_cross_check_skipped_while_disabled() -> None:
    config = TaosConfig.model_validate({"risk": {"daily_loss_pct": "1", "max_risk_per_trade_pct":
                                                 "0.5"}})  # fmt: skip
    assert validate_combinations(config) == []


def test_parse_config_refuses_an_enabled_autopilot_above_risk() -> None:
    text = "risk:\n  daily_loss_pct: 3\nautopilot:\n  enabled: true\n  stop_on_daily_loss_pct: 3\n"
    with pytest.raises(ConfigError):
        parse_config(text)


# --- U4a: kunci autopilot bisa diedit; menyalakan = pelonggaran -------------------------------


def test_every_autopilot_key_is_editable_from_the_web() -> None:
    keys = set(TaosConfig().autopilot.model_dump())
    paths = {f"autopilot.{k}" for k in keys}

    assert all(spec_for(p) is not None for p in paths)
    assert bounds(BY_PATH["autopilot.max_active"]) == (Decimal(1), Decimal(5))
    assert bounds(BY_PATH["autopilot.interval_minutes"]) == (Decimal(5), Decimal(1440))
    assert "settings-apply" in {row[0] for row in U4_SPECS}


@pytest.mark.parametrize(
    ("path", "old", "new", "verdict"),
    [("autopilot.enabled", False, True, "loosens"), ("autopilot.enabled", True, False, "tightens"),
     ("autopilot.interval_minutes", 360, 60, "loosens"),
     ("autopilot.interval_minutes", 60, 360, "tightens"),
     ("autopilot.max_active", 3, 4, "loosens"), ("autopilot.max_actions_per_day", 5, 4, "tightens"),
     ("autopilot.max_backtests_per_day", 6, 8, "loosens"),
     ("autopilot.cooldown_hours", 24, 12, "loosens"),
     ("autopilot.cooldown_hours", 24, 48, "tightens"),
     ("autopilot.stop_on_daily_loss_pct", Decimal(2), Decimal("2.5"), "loosens"),
     ("autopilot.stop_on_drawdown_pct", Decimal(6), Decimal(5), "tightens"),
     ("autopilot.dev_mode", False, True, "loosens"),
     ("autopilot.dev_mode", True, False, "tightens")],
)  # fmt: skip
def test_direction_of_each_autopilot_change(
    path: str, old: object, new: object, verdict: str
) -> None:
    spec = BY_PATH[path]

    assert classify(spec, old, new) == verdict


def test_enabling_on_live_is_staged_and_disabling_is_immediate() -> None:
    raw, config = load_raw(LIVE), parse_config(LIVE)

    on = plan(raw, config, [Change("autopilot.enabled", True)], delay=True)
    assert [r.applied for r in on.rows] == ["staged"]
    assert on.staged[0].path == "autopilot.enabled"

    enabled = LIVE.replace("enabled: false", "enabled: true")
    off = plan(load_raw(enabled), parse_config(enabled), [Change("autopilot.enabled", False)],
               delay=True)  # fmt: skip
    assert [r.applied for r in off.rows] == ["now"]
    assert off.now_raw["autopilot"]["enabled"] is False


# --- mode pengembangan: tanpa kuota/cooldown/jeda, hanya di profil bukan uang sungguhan ------

REAL = LIVE.replace("testnet: true", "testnet: false")


def _dev(base: str, extra: str = "") -> str:
    return base.replace("enabled: false", "enabled: true\n  dev_mode: true" + extra)


def test_dev_mode_is_off_by_default() -> None:
    assert TaosConfig().autopilot.dev_mode is False


def test_a_short_interval_needs_dev_mode() -> None:
    fast = LIVE.replace("enabled: false", "enabled: true\n  interval_minutes: 10")
    with pytest.raises(ConfigError, match="interval_minutes"):
        parse_config(fast)

    assert parse_config(_dev(LIVE, "\n  interval_minutes: 10")).autopilot.interval_minutes == 10


def test_dev_mode_is_refused_on_a_real_money_profile() -> None:
    with pytest.raises(ConfigError, match="dev_mode"):
        parse_config(_dev(REAL))
    with pytest.raises(ConfigError, match="dev_mode"):
        parse_config(_dev(REAL.replace("mode: live_micro", "mode: live")))

    assert parse_config(_dev(LIVE)).autopilot.dev_mode is True


def test_turning_dev_mode_off_applies_without_restart_but_on_needs_one() -> None:
    from taos.autopilot.live_config import tighter  # noqa: PLC0415
    from taos.config.autopilot_schema import AutopilotConfig  # noqa: PLC0415

    dev, plain = AutopilotConfig(dev_mode=True), AutopilotConfig()

    assert tighter(dev, plain).dev_mode is False
    assert tighter(plain, dev).dev_mode is False
    assert tighter(dev, dev).dev_mode is True


def test_dev_mode_is_refused_on_real_money_even_while_disabled() -> None:
    """Review H: pemeriksaan dulu hanya jalan bila `enabled`; config mati + dev_mode di uang
    sungguhan termuat dan jeda run-now jadi 0."""
    off = REAL.replace("enabled: false", "enabled: false\n  dev_mode: true")
    with pytest.raises(ConfigError, match="dev_mode"):
        parse_config(off)
    slow = LIVE.replace("enabled: false", "enabled: false\n  interval_minutes: 10")
    with pytest.raises(ConfigError, match="interval_minutes"):
        parse_config(slow)
