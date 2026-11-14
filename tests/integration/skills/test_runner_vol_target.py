"""`vol_target` hanya mengusulkan: plafon `max_order_pct` profil dan Risk Engine tetap berlaku."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.skills.schema import VolTarget
from tests.integration.oms.stack import SYMBOL, Stack, make_stack
from tests.integration.skills.test_runner import CROSS_UP, ScriptedMarket, _run, _runner, example

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _sizing(**kw: object) -> VolTarget:
    return VolTarget.model_validate({"type": "vol_target", "period": 14, **kw})


def test_proposal_above_the_profile_cap_is_clipped_to_max_order_pct(stack: Stack) -> None:
    # Volatilitas ~1%: target 50% -> usulan 100% ekuitas (plafon max_pct), di atas batas profil.
    strategy = example(sizing=_sizing(target_pct="50", max_pct="100"))
    runner = _runner(stack, strategy, ScriptedMarket(stack, list(CROSS_UP)))
    [step] = _run(runner, strategy)

    assert step.status == "submitted", step  # type: ignore[attr-defined]
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    limit_pct = stack.oms.limits_for(runner.strategy_ids[strategy.spec.name]).config.max_order_pct
    equity = stack.oms.snapshot().equity
    assert position.qty * D(100) <= equity * limit_pct / 100 * D("1.02")
    assert position.qty * D(100) < equity  # jelas bukan 100% ekuitas


def test_small_target_gives_a_proportionally_small_position(stack: Stack) -> None:
    strategy = example(sizing=_sizing(target_pct="0.05", max_pct="100"))
    [step] = _run(_runner(stack, strategy, ScriptedMarket(stack, list(CROSS_UP))), strategy)

    assert step.status == "submitted", step  # type: ignore[attr-defined]
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty * D(100) < stack.oms.snapshot().equity * D("0.15")  # ~5% ekuitas


def test_not_enough_candles_for_the_volatility_window_rejects_the_trade(stack: Stack) -> None:
    strategy = example(sizing=_sizing(target_pct="1", max_pct="10", period=400))
    # Lookback strategi ikut naik karena sizing; candle yang tersedia (151) tidak cukup: no_data.
    [step] = _run(_runner(stack, strategy, ScriptedMarket(stack, list(CROSS_UP))), strategy)

    assert step.status == "no_data", step  # type: ignore[attr-defined]
