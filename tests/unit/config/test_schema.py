from decimal import Decimal

import pytest
from pydantic import ValidationError

from taos.config.schema import RiskConfig, TaosConfig, VenueConfig


def test_root_defaults() -> None:
    config = TaosConfig()

    assert config.mode == "paper"
    assert config.base_currency == "USDT"
    assert config.equity_allocation == Decimal("300")


def test_llm_defaults() -> None:
    llm = TaosConfig().llm

    assert llm.provider == "anthropic"
    assert llm.model == "claude-sonnet-5-5"
    assert dict(llm.aux) == {"summarize": "claude-haiku-5-5", "compress": "claude-haiku-5-5"}
    assert llm.research_budget_usd == Decimal("20")
    assert llm.cost_ratio_monthly == Decimal("10")


def test_default_venue_is_single_paper_venue() -> None:
    venues = TaosConfig().venues

    assert list(venues) == ["paper"]
    assert venues["paper"].type == "paper"
    assert venues["paper"].market == "spot"
    assert venues["paper"].min_notional is None


def test_risk_defaults() -> None:
    risk = TaosConfig().risk

    assert dict(risk.allowlist) == {}
    assert risk.max_order_pct == Decimal("2")
    assert risk.max_micro_order_usd == Decimal("15")
    assert risk.max_asset_exposure_pct == Decimal("10")
    assert risk.max_gross_exposure_pct == Decimal("30")
    assert risk.max_leverage == Decimal("3")
    assert risk.max_risk_per_trade_pct == Decimal("1")
    assert risk.daily_loss_pct == Decimal("3")
    assert risk.max_drawdown_pct == Decimal("10")
    assert risk.max_price_age_s == 10
    assert risk.emergency_slippage_pct == Decimal("3")
    assert risk.require_stop_loss is True
    assert risk.min_stop_atr_mult == Decimal("0.5")
    assert risk.stop_attach_timeout_s == 10


def test_gateway_and_heartbeat_defaults() -> None:
    config = TaosConfig()

    assert config.gateway.telegram.allowed_user_ids == ()
    assert config.gateway.telegram.notify_level == "trades"
    assert config.heartbeat.url is None


def test_financial_numbers_are_decimal() -> None:
    risk = TaosConfig().risk

    for name in ("max_order_pct", "max_leverage", "daily_loss_pct", "min_stop_atr_mult"):
        assert isinstance(getattr(risk, name), Decimal), name


def test_models_are_frozen() -> None:
    config = TaosConfig()

    with pytest.raises(ValidationError, match="frozen"):
        config.mode = "live"  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(ValidationError, match="frozen"):
        config.risk.max_order_pct = Decimal(50)  # pyright: ignore[reportAttributeAccessIssue]


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="max_order_pc"):
        RiskConfig.model_validate({"max_order_pc": "5"})


@pytest.mark.parametrize(
    ("field", "value"),
    [("mode", "yolo"), ("base_currency", "EUR")],
)
def test_root_enums_are_enforced(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match=field):
        TaosConfig.model_validate({field: value})


def test_float_input_is_rejected_for_money() -> None:
    with pytest.raises(ValidationError, match="equity_allocation"):
        TaosConfig.model_validate({"equity_allocation": 0.1})


def test_ccxt_venue_requires_exchange() -> None:
    with pytest.raises(ValidationError, match="exchange"):
        VenueConfig.model_validate({"type": "ccxt", "market": "spot"})


def test_min_notional_is_decimal() -> None:
    venue = VenueConfig.model_validate(
        {"type": "ccxt", "exchange": "binance", "market": "spot", "min_notional": "5"}
    )

    assert venue.min_notional == Decimal("5")


def test_board_delegate_iteration_pool_default_matches_delegator() -> None:
    from taos.agents.delegate import ITERATION_POOL  # noqa: PLC0415

    assert TaosConfig().pipeline.delegate_iteration_pool == ITERATION_POOL


@pytest.mark.parametrize("pool", [0, 7, 401])
def test_board_delegate_iteration_pool_is_bounded(pool: int) -> None:
    # Di bawah iterasi satu child (8), tidak ada child yang bisa berjalan sama sekali.
    with pytest.raises(ValidationError, match="delegate_iteration_pool"):
        TaosConfig.model_validate({"pipeline": {"delegate_iteration_pool": pool}})
