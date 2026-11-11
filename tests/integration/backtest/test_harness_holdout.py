"""Holdout akhir dan catatan cakupan riwayat untuk walk-forward (F8, B48).

Holdout: periode terakhir disisihkan, tidak pernah dipakai seleksi maupun jendela, dan dilaporkan
sekali dengan set yang dipilih jendela train terakhir. Cakupan: jendela yang riwayat bursanya
lebih pendek dari periodenya dilewati dengan peringatan, bukan diisi hasil yang menyesatkan.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest.engine import run_backtest
from taos.backtest.grid import Variant, expand, format_params, parse_grid
from taos.backtest.harness import (
    HarnessError,
    Objective,
    WalkForwardPlan,
    run_sweep,
    run_walkforward,
)
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult
from taos.config.schema import TaosConfig
from taos.marketdata.source import timeframe_delta
from taos.skills.loader import Strategy
from tests.integration.backtest import scenario as sc
from tests.integration.backtest import walk

D = Decimal
H = sc.HOUR
# Untung di [20, 68), rugi besar di holdout [68, 92): set terbaik berubah bila holdout diintip.
PEEK_PLAN = [("win", 22), ("win", 40), ("loss", 70), ("loss", 80)]
SIZES = "sizing.pct=1,1.5,2"
ANY = Objective(min_trades=0)
HOLDOUT_PLAN = WalkForwardPlan(train=H * 24, test=H * 24, holdout=H * 24)


def _at(index: int) -> datetime:
    return sc.T0 + H * index


def _options(start: int, end: int) -> BacktestOptions:
    return BacktestOptions(start=_at(start), end=_at(end), slippage_bps=D(0))


def _variants(tmp_path: Path, *grid: str) -> tuple[Variant, ...]:
    base = sc.strategy(tmp_path)
    return expand(base, parse_grid(list(grid), base.spec))[0]


Call = tuple[BacktestOptions, datetime, str]


def _spy(calls: list[Call]):  # type: ignore[no-untyped-def]
    def run(
        strategy: Strategy, config: TaosConfig, data: BacktestData, options: BacktestOptions
    ) -> BacktestResult:
        last_close = max(
            c.open_time + timeframe_delta(c.timeframe) for s in data.candles.values() for c in s
        )
        sizing = str(strategy.spec.model_dump()["sizing"]["pct"])
        calls.append((options, last_close, sizing))
        return run_backtest(strategy, config, data, options)

    return run


# --- holdout ----------------------------------------------------------------------------------


def test_holdout_candles_never_reach_any_selection_run(tmp_path: Path) -> None:
    variants = _variants(tmp_path, SIZES)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    calls: list[Call] = []

    result = run_walkforward(
        variants, sc.config(), data, _options(20, 92), HOLDOUT_PLAN, ANY, run=_spy(calls)
    )
    peeking = run_sweep(variants, sc.config(), data, _options(20, 92), ANY)

    # Kontrol: seleksi yang ikut melihat holdout memilih set lain, jadi data ini membuktikan.
    assert peeking.best is not None
    assert format_params(peeking.rows[peeking.best].params) == "sizing.pct=1"
    [window] = result.windows  # hanya [20, 68) yang dipakai jendela
    assert window.window.test_end == _at(68)
    assert window.chosen is not None
    assert format_params(window.chosen) == "sizing.pct=2"
    holdout_calls = [c for c in calls if c[0].end == _at(92)]
    selection = [c for c in calls if c not in holdout_calls]
    assert len(selection) == 4  # 3 set di train + 1 di test
    assert all(last_close <= _at(68) and o.end <= _at(68) for o, last_close, _ in selection)
    [(options, _, sizing)] = holdout_calls
    assert (options.start, sizing) == (_at(68), "2")  # set dari jendela train terakhir
    holdout = result.holdout
    assert holdout is not None
    assert holdout.source_window == 1
    assert holdout.result is not None
    assert holdout.result.metrics.net_return_pct < 0
    assert result.equity[-1].at == _at(68)  # headline OOS tidak memuat holdout
    assert result.to_dict()["holdout"]["chosen"] == {"sizing.pct": "2"}  # type: ignore[index]


def test_holdout_stays_flat_when_the_last_window_chose_nothing(tmp_path: Path) -> None:
    variants = _variants(tmp_path, SIZES)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    strict = Objective(max_drawdown_pct=D("0.0001"), min_trades=0)

    result = run_walkforward(variants, sc.config(), data, _options(20, 92), HOLDOUT_PLAN, strict)

    holdout = result.holdout
    assert holdout is not None
    assert holdout.result is None
    assert holdout.skipped_reason is not None
    assert "window 1" in holdout.skipped_reason


def test_holdout_must_leave_room_for_a_window(tmp_path: Path) -> None:
    variants = _variants(tmp_path)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 24, test=H * 24, holdout=H * 48)

    with pytest.raises(HarnessError, match="too short"):
        run_walkforward(variants, sc.config(), data, _options(20, 92), plan, ANY)
    with pytest.raises(HarnessError, match="holdout"):
        run_walkforward(
            variants, sc.config(), data, _options(20, 92),
            WalkForwardPlan(train=H * 24, test=H * 24, holdout=H * 0), ANY,
        )  # fmt: skip


def test_without_holdout_there_is_no_holdout_block(tmp_path: Path) -> None:
    variants = _variants(tmp_path)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 24, test=H * 24)

    result = run_walkforward(variants, sc.config(), data, _options(20, 92), plan, ANY)

    assert result.holdout is None
    assert result.to_dict()["holdout"] is None


# --- cakupan riwayat --------------------------------------------------------------------------


def test_window_with_short_history_is_skipped_not_run(tmp_path: Path) -> None:
    """Riwayat bursa mulai di candle 30 (mis. Hyperliquid ~5000 candle): train jendela 1 hanya
    punya 14 dari 24 candle dan ATR belum ada; hasilnya menyesatkan, jadi jendela dilewati."""
    [base] = _variants(tmp_path)
    rows = [c for c in walk.script([("win", 50)], total=92) if c.open_time >= _at(30)]
    calls: list[Call] = []
    plan = WalkForwardPlan(train=H * 24, test=H * 24)

    result = run_walkforward(
        (base,), sc.config(), walk.data(rows), _options(20, 92), plan, ANY, run=_spy(calls)
    )

    first, second = result.windows
    assert first.skipped_reason is not None
    assert "insufficient history" in first.skipped_reason
    assert "ATR history starts" in first.skipped_reason  # catatan mesin dipakai ulang
    assert "of 24 candles" in first.skipped_reason
    assert first.out_of_sample is None
    assert all(o.start >= _at(44) for o, _, _ in calls)  # jendela 1 tidak pernah dijalankan
    assert second.out_of_sample is not None
    assert any("shorter than the requested period" in w for w in result.warnings)


def test_a_single_missing_candle_does_not_skip_the_window(tmp_path: Path) -> None:
    [base] = _variants(tmp_path)
    rows = walk.script([("win", 50)], total=200)
    holed = [c for c in rows if c.open_time != _at(150)]
    plan = WalkForwardPlan(train=H * 48, test=H * 120)

    result = run_walkforward((base,), sc.config(), walk.data(holed), _options(20, 188), plan, ANY)

    [window] = result.windows
    assert window.skipped_reason is None  # 119 dari 120 candle (>= 99%)
    assert any("119 of 120 candles" in n for n in result.notes)  # tetap dicatat


def test_holdout_with_missing_history_is_skipped(tmp_path: Path) -> None:
    [base] = _variants(tmp_path)
    rows = [c for c in walk.script(PEEK_PLAN, total=92) if c.open_time < _at(80)]

    result = run_walkforward(
        (base,), sc.config(), walk.data(rows), _options(20, 92), HOLDOUT_PLAN, ANY
    )

    assert result.holdout is not None
    assert result.holdout.result is None
    assert result.holdout.skipped_reason is not None
    assert "insufficient history" in result.holdout.skipped_reason


def test_sweep_warns_when_history_is_shorter_than_the_period(tmp_path: Path) -> None:
    variants = _variants(tmp_path, "sizing.pct=1,2")
    rows = [c for c in walk.script(PEEK_PLAN, total=92) if c.open_time >= _at(30)]

    result = run_sweep(variants, sc.config(), walk.data(rows), _options(20, 92), ANY)

    assert any("ATR history starts" in w for w in result.warnings)
    assert any("of 72 candles" in w for w in result.warnings)
