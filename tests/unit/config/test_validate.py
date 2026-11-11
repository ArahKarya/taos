from typing import Any

import pytest

from taos.config.schema import TaosConfig
from taos.config.validate import ConfigIssue, validate_combinations

BINANCE = {"type": "ccxt", "exchange": "binance", "market": "spot"}


def _config(**overrides: Any) -> TaosConfig:
    return TaosConfig.model_validate(overrides)


def _fields(issues: list[ConfigIssue]) -> set[str]:
    return {issue.field for issue in issues}


def test_defaults_are_valid() -> None:
    assert validate_combinations(TaosConfig()) == []


def test_daily_loss_must_cover_risk_per_trade() -> None:
    issues = validate_combinations(
        _config(risk={"daily_loss_pct": "0.5", "max_risk_per_trade_pct": "1"})
    )

    assert _fields(issues) == {"risk.daily_loss_pct"}
    assert "max_risk_per_trade_pct" in issues[0].reason


def test_asset_exposure_must_not_exceed_gross() -> None:
    issues = validate_combinations(
        _config(risk={"max_asset_exposure_pct": "40", "max_gross_exposure_pct": "30"})
    )

    assert _fields(issues) == {"risk.max_asset_exposure_pct"}
    assert "max_gross_exposure_pct" in issues[0].reason


@pytest.mark.parametrize("value", ["0", "-1", "100.01", "250"])
def test_percentages_must_be_within_0_and_100(value: str) -> None:
    issues = validate_combinations(_config(risk={"max_drawdown_pct": value}))

    assert "risk.max_drawdown_pct" in _fields(issues)


@pytest.mark.parametrize(
    "field",
    [
        "risk.max_order_pct",
        "risk.max_asset_exposure_pct",
        "risk.max_gross_exposure_pct",
        "risk.max_risk_per_trade_pct",
        "risk.daily_loss_pct",
        "risk.max_drawdown_pct",
        "risk.emergency_slippage_pct",
        "llm.cost_ratio_monthly",
    ],
)
def test_every_percentage_field_is_checked(field: str) -> None:
    section, name = field.split(".")

    issues = validate_combinations(_config(**{section: {name: "0"}}))

    assert field in _fields(issues)


def test_hundred_percent_is_allowed() -> None:
    issues = validate_combinations(_config(risk={"max_drawdown_pct": "100"}))

    assert issues == []


def test_leverage_must_be_at_least_one() -> None:
    issues = validate_combinations(_config(risk={"max_leverage": "0.5"}))

    assert _fields(issues) == {"risk.max_leverage"}


def test_order_size_must_reach_min_notional() -> None:
    venue = {**BINANCE, "min_notional": "10"}

    issues = validate_combinations(
        _config(mode="shadow", equity_allocation="300", venues={"binance": venue})
    )

    assert _fields(issues) == {"venues.binance.min_notional"}
    # 300 x 2% = 6 < 10, modal minimum = 10 / 2% = 500
    assert "500" in issues[0].reason
    assert "6" in issues[0].reason


def test_min_notional_rule_does_not_apply_in_live_micro() -> None:
    venue = {**BINANCE, "min_notional": "10"}

    issues = validate_combinations(
        _config(mode="live_micro", equity_allocation="300", venues={"binance": venue})
    )

    assert issues == []


def test_min_notional_satisfied() -> None:
    venue = {**BINANCE, "min_notional": "5"}

    issues = validate_combinations(_config(mode="shadow", venues={"binance": venue}))

    assert issues == []


@pytest.mark.parametrize("mode", ["shadow", "live_micro", "live"])
def test_non_paper_mode_requires_non_paper_venue(mode: str) -> None:
    issues = validate_combinations(_config(mode=mode))

    assert _fields(issues) == {"mode"}
    assert "venue" in issues[0].reason


def test_non_paper_mode_with_real_venue_is_valid() -> None:
    issues = validate_combinations(_config(mode="live", venues={"binance": BINANCE}))

    assert issues == []


def test_multiple_violations_are_all_reported() -> None:
    issues = validate_combinations(
        _config(
            mode="live",
            risk={"daily_loss_pct": "0.5", "max_asset_exposure_pct": "50", "max_leverage": "0"},
        )
    )

    assert _fields(issues) >= {
        "mode",
        "risk.daily_loss_pct",
        "risk.max_asset_exposure_pct",
        "risk.max_leverage",
    }


def test_issue_renders_field_and_reason() -> None:
    issue = ConfigIssue(field="risk.max_leverage", reason="must be >= 1 (got 0.5)")

    assert str(issue) == "risk.max_leverage: must be >= 1 (got 0.5)"


# --- Hyperliquid (F6L-2, B37) ---------------------------------------------------------------

HL = {"type": "ccxt", "exchange": "hyperliquid", "market": "perp", "testnet": True}


def test_hyperliquid_testnet_perp_in_usdc_is_valid() -> None:
    assert validate_combinations(_config(base_currency="USDC", venues={"hl": HL})) == []


@pytest.mark.parametrize(
    ("override", "field", "words"),
    [
        ({"market": "spot"}, "venues.hl.market", "perp"),
        ({"testnet": False}, "venues.hl.testnet", "mainnet belum didukung"),
    ],
)
def test_hyperliquid_venue_rules(override: dict[str, Any], field: str, words: str) -> None:
    issues = validate_combinations(_config(base_currency="USDC", venues={"hl": HL | override}))

    assert _fields(issues) == {field}
    assert words in issues[0].reason


def test_hyperliquid_profile_must_count_in_usdc() -> None:
    issues = validate_combinations(_config(venues={"hl": HL}))

    assert _fields(issues) == {"base_currency"}
    assert "USDC" in issues[0].reason
