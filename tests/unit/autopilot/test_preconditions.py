"""A1 §2.1: pra-syarat. Kesehatan gagal = halt; lainnya = siklus dilewati."""

from dataclasses import replace
from decimal import Decimal

import pytest

from taos.autopilot.preconditions import Health, check
from taos.config.autopilot_schema import AutopilotConfig

CONFIG = AutopilotConfig(enabled=True)
HEALTHY = Health(
    kill_scopes=(), reconciliation=(("binance", "ok"), ("hl", "dust_only")), pending_fees=0,
    daily_loss_pct=Decimal("0.5"), drawdown_pct=Decimal(1), budget_reason=None,
)  # fmt: skip


def test_healthy_profile_passes() -> None:
    assert check(HEALTHY, CONFIG).kind == "ok"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"kill_scopes": ("global: kill",)}, "kill_switch"),
        ({"reconciliation": (("binance", "mismatch"),)}, "reconciliation"),
        ({"reconciliation": (("binance", "error"),)}, "reconciliation"),
        ({"reconciliation": (("binance", None),)}, "reconciliation"),
        ({"reconciliation": (("binance", "stale"),)}, "reconciliation"),
        ({"daily_loss_pct": Decimal(2)}, "daily_loss"),
        ({"drawdown_pct": Decimal("6.01")}, "drawdown"),
    ],
)
def test_health_failures_halt(changes: dict[str, object], code: str) -> None:
    gate = check(replace(HEALTHY, **changes), CONFIG)  # pyright: ignore[reportArgumentType]

    assert (gate.kind, gate.code) == ("halt", code)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"pending_fees": 1}, "pending_fees"),
        ({"daily_loss_pct": None}, "equity_unknown"),
        ({"drawdown_pct": None}, "equity_unknown"),
        ({"budget_reason": "LLM budget for today is used up"}, "llm_budget"),
    ],
)
def test_other_failures_skip(changes: dict[str, object], code: str) -> None:
    gate = check(replace(HEALTHY, **changes), CONFIG)  # pyright: ignore[reportArgumentType]

    assert (gate.kind, gate.code) == ("skip", code)


def test_just_below_the_stop_limits_passes() -> None:
    near = replace(HEALTHY, daily_loss_pct=Decimal("1.99"), drawdown_pct=Decimal("5.99"))

    assert check(near, CONFIG).kind == "ok"
