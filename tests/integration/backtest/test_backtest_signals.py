"""Backtest sumber sinyal B52: `regime` ikut diputar (deterministik); `event` dilewati dengan
catatan yang jelas (FR-SKL-06), seperti bagian LLM lain."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest.engine import BacktestData, BacktestError, BacktestOptions, run_backtest
from taos.domain.types import Candle
from taos.skills.loader import Strategy
from taos.skills.schema import EventSignal, Regime
from tests.integration.backtest import scenario as sc

D = Decimal
EVENT = {"type": "event", "sources": [{"channel": "rss", "url": "https://feeds.example.org/x"}]}


def _run(strategy: Strategy, candles: list[Candle]):  # type: ignore[no-untyped-def]
    data = BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})
    end = candles[-1].open_time + sc.HOUR
    options = BacktestOptions(start=sc.START, end=end, slippage_bps=D(0))
    return run_backtest(strategy, sc.config(), data, options)


def _with(base: Strategy, *signals: object) -> Strategy:
    return replace(base, spec=base.spec.model_copy(update={"signals": signals}))


def test_regime_filter_is_backtested(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)
    trigger = base.spec.signals[0]
    calm_only = Regime(type="regime", atr_period=3, vol_lookback=10, vol_max_pct=D(50))
    trending = Regime(type="regime", er_period=3, er_min=D("0.3"))

    assert len(_run(base, sc.stop_case()).trades) == 1
    # Candle breakout melebarkan range: ATR di puncak pita -> regime memblokir masuk.
    assert _run(_with(base, calm_only, trigger), sc.stop_case()).trades == ()
    assert len(_run(_with(base, trending, trigger), sc.stop_case()).trades) == 1


def test_regime_decision_does_not_see_future_candles(tmp_path: Path) -> None:
    """Data setelah candle masuk diubah total: masuk tetap sama (tanpa lookahead)."""
    base = sc.strategy(tmp_path)
    spec = _with(base, Regime(type="regime", er_period=3, er_min=D("0.3")), base.spec.signals[0])
    candles = sc.stop_case()
    later = [sc.bar(22, "103", "200", "103", "199"), sc.bar(23, "199", "200", "198", "199")]
    other = [*candles[:22], *later]

    first = _run(spec, candles).trades[0]
    second = _run(spec, other).trades[0]

    assert (first.entry_at, first.entry_price, first.qty) == (
        second.entry_at, second.entry_price, second.qty,
    )  # fmt: skip


def test_event_part_is_skipped_with_a_clear_note(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)
    with_event = _with(base, base.spec.signals[0], EventSignal.model_validate(EVENT))

    result = _run(with_event, sc.stop_case())

    assert len(result.trades) == len(_run(base, sc.stop_case()).trades)
    assert any("event" in n and "FR-SKL-06" in n and "not backtested" in n for n in result.notes)


def test_event_only_strategy_has_nothing_to_backtest(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)
    trigger = EventSignal.model_validate({**EVENT, "role": "trigger"})
    with pytest.raises(BacktestError, match="no script trigger"):
        _run(_with(base, trigger), sc.stop_case())


def _status(base: Strategy, status: str) -> Strategy:
    return replace(base, spec=base.spec.model_copy(update={"status": status}))


def test_watch_strategy_is_simulated_with_entries_and_a_note(tmp_path: Path) -> None:
    """Status `watch` (kurator) melarang posisi BARU di live. Backtest menilai ide strategi: tanpa
    ini strategi watch selalu 0 trade dan terlihat seperti tidak pernah memberi sinyal."""
    base = sc.strategy(tmp_path)

    watched = _run(_status(base, "watch"), sc.stop_case())

    assert len(watched.trades) == len(_run(base, sc.stop_case()).trades) == 1
    assert any("status watch" in n and "new positions" in n for n in watched.notes)


def test_non_watch_strategy_gets_no_watch_note(tmp_path: Path) -> None:
    result = _run(sc.strategy(tmp_path), sc.stop_case())

    assert not any("status watch" in n for n in result.notes)
