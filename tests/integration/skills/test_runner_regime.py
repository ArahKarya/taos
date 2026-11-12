"""Filter `regime` di runner (B52): hanya membatasi sisi yang dibuka, tanpa lookahead."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.domain.types import Candle
from taos.skills.schema import EmaCross, Regime
from tests.integration.oms.stack import SYMBOL, Stack, make_stack
from tests.integration.skills.test_runner import ScriptedMarket, _run, _runner, example

D = Decimal
EMA = EmaCross(type="ema_cross", fast=20, slow=50)


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _regime(**kw: object) -> Regime:
    return Regime.model_validate({"type": "regime", **kw})


def test_regime_that_agrees_lets_the_trigger_enter(stack: Stack) -> None:
    strategy = example(signals=(_regime(trend_ema=20, trend_slope_bars=1), EMA))
    [step] = _run(_runner(stack, strategy, ScriptedMarket(stack)), strategy)

    assert step.status == "submitted", step  # type: ignore[attr-defined]


def test_regime_that_blocks_turns_the_entry_into_ignored(stack: Stack) -> None:
    # Candle terakhir melompat: ATR di puncak pita, di atas vol_max_pct.
    strategy = example(signals=(_regime(atr_period=5, vol_lookback=20, vol_max_pct=90), EMA))
    [step] = _run(_runner(stack, strategy, ScriptedMarket(stack)), strategy)

    assert step.status == "ignored", step  # type: ignore[attr-defined]
    assert "regime" in step.detail  # type: ignore[attr-defined]
    assert stack.conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0] == 0


def test_regime_never_blocks_an_exit(stack: Stack) -> None:
    strategy = example(signals=(_regime(trend_ema=20, trend_slope_bars=1), EMA))
    market = ScriptedMarket(stack)
    runner = _runner(stack, strategy, market)
    _run(runner, strategy)

    from tests.integration.skills.test_runner import CROSS_DOWN  # noqa: PLC0415

    market.closes = list(CROSS_DOWN)  # tren turun: regime hanya mengizinkan short
    [exit_step] = _run(runner, strategy)

    assert exit_step.status == "submitted", exit_step  # type: ignore[attr-defined]
    assert stack.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]


@dataclass
class _WithOpenCandle(ScriptedMarket):
    """Feed yang juga mengirim candle berjalan (belum tutup) dengan harga ekstrem."""

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        rows = super().candles(symbol, timeframe, limit)
        last = rows[-1]
        crash = Candle("paper", symbol, timeframe, last.open_time + timedelta(hours=4), D(50),
                       D(50), D(1), D(1), D(10), closed=False)  # fmt: skip
        return [*rows, crash]


def test_regime_ignores_the_candle_still_forming(stack: Stack) -> None:
    """Tanpa lookahead: candle yang belum tutup tidak pernah masuk hitungan regime."""
    strategy = example(signals=(_regime(trend_ema=20, trend_slope_bars=1), EMA))
    [step] = _run(_runner(stack, strategy, _WithOpenCandle(stack)), strategy)

    assert step.status == "submitted", step  # type: ignore[attr-defined]
