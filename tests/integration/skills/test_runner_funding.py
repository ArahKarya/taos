"""Komponen funding `regime` di runner (perps): funding diteruskan eksplisit, tidak ada -> tidak
ada sisi yang dibuka, dan spot menolak strategi ber-funding sejak startup (fail-closed)."""

from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest

from taos.skills.schema import EmaCross, Regime
from tests.integration.oms.stack import Stack, make_stack
from tests.integration.skills.test_runner import (
    CROSS_DOWN,
    CROSS_UP,
    ScriptedMarket,
    _run,
    _runner,
    example,
)

D = Decimal
EMA = EmaCross(type="ema_cross", fast=20, slow=50)
FUNDING = Regime.model_validate({"type": "regime", "funding_max_pct_hour": "0.01"})


@dataclass
class FundingMarket(ScriptedMarket):
    rate: Decimal | None = None
    boom: bool = False

    def funding_rate(self, symbol: str) -> Decimal:
        if self.boom or self.rate is None:
            raise ValueError("funding feed down")
        return self.rate


@pytest.fixture
def perp(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path, perp=True)
    yield built
    built.conn.close()


def _step(stack: Stack, market: ScriptedMarket, **spec: object) -> object:
    strategy = example(signals=(FUNDING, EMA), **spec)
    [step] = _run(_runner(stack, strategy, market), strategy)
    return step


def test_expensive_long_funding_blocks_the_long_entry(perp: Stack) -> None:
    step = _step(perp, FundingMarket(perp, list(CROSS_UP), rate=D("0.0002")))

    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert "funding" in step.detail  # type: ignore[attr-defined]
    assert perp.conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0] == 0


def test_neutral_funding_lets_the_long_enter(perp: Stack) -> None:
    step = _step(perp, FundingMarket(perp, list(CROSS_UP), rate=D("0.00005")))

    assert step.status == "submitted", step  # type: ignore[attr-defined]


def test_negative_funding_blocks_the_short_but_not_the_long_side(perp: Stack) -> None:
    short = _step(perp, FundingMarket(perp, list(CROSS_DOWN), rate=D("-0.0002")), sides="both")

    assert short.status == "ignored", short  # type: ignore[attr-defined]


def test_positive_funding_still_allows_the_short(perp: Stack) -> None:
    short = _step(perp, FundingMarket(perp, list(CROSS_DOWN), rate=D("0.0002")), sides="both")

    assert short.status == "submitted", short  # type: ignore[attr-defined]


def test_funding_feed_error_is_fail_closed(perp: Stack) -> None:
    step = _step(perp, FundingMarket(perp, list(CROSS_UP), boom=True))

    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert "funding unavailable" in step.detail  # type: ignore[attr-defined]


def test_market_without_funding_support_is_fail_closed(perp: Stack) -> None:
    step = _step(perp, ScriptedMarket(perp, list(CROSS_UP)))

    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert "funding unavailable" in step.detail  # type: ignore[attr-defined]


def test_spot_venue_refuses_a_funding_strategy_at_startup(tmp_path: Path) -> None:
    spot = make_stack(tmp_path)
    try:
        strategy = example(signals=(FUNDING, EMA))
        with pytest.raises(ValueError, match="funding"):
            _runner(spot, strategy, ScriptedMarket(spot))
    finally:
        spot.conn.close()
