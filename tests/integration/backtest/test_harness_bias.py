"""Review F8: bias yang mempercantik hasil harness (M1-M3) dan kasus tepi (L4-L7)."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest import grid as grid_module
from taos.backtest.engine import run_backtest
from taos.backtest.grid import GridError, Variant, expand, parse_grid
from taos.backtest.harness import (
    Objective,
    WalkForwardPlan,
    oos_metrics,
    run_sweep,
    run_walkforward,
    select_best,
    stitch,
)
from taos.backtest.harness_results import Window, WindowResult
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult
from taos.config.schema import TaosConfig
from taos.eval.metrics import (
    EquityPoint,
    Metrics,
    compute_metrics,
    daily_returns,
    filled_daily_returns,
    sharpe_ratio,
)
from taos.skills.loader import Strategy
from tests.integration.backtest import scenario as sc
from tests.integration.backtest import walk

D = Decimal
H = sc.HOUR
DAY = timedelta(days=1)
PLAN = [("win", 22), ("win", 40), ("loss", 70), ("loss", 80)]
ANY = Objective(min_trades=0)


def _at(index: int) -> datetime:
    return sc.T0 + H * index


def _options(start: int, end: int, **kw: object) -> BacktestOptions:
    return BacktestOptions(start=_at(start), end=_at(end), slippage_bps=D(0), **kw)  # type: ignore[arg-type]


def _variants(tmp_path: Path, *grid: str) -> tuple[Variant, ...]:
    base = sc.strategy(tmp_path)
    return expand(base, parse_grid(list(grid), base.spec))[0]


# --- M1: posisi terbuka ditutup paksa di akhir jendela, dengan fee dan slippage ----------------


def _open_at_end() -> BacktestData:
    """Breakout di candle 64, masuk di open 65; periode berakhir di 68 dengan posisi terbuka."""
    rows = walk.script([("win", 22), ("win", 64)], total=72)
    return walk.data(rows)


def test_engine_force_closes_open_positions_at_the_last_close(tmp_path: Path) -> None:
    strategy = sc.strategy(tmp_path)
    data = _open_at_end()
    opts = BacktestOptions(start=_at(20), end=_at(68), slippage_bps=D(5))

    held = run_backtest(strategy, sc.config(), data, opts)
    closed = run_backtest(strategy, sc.config(), data, replace(opts, close_at_end=True))

    assert held.trades[-1].exit_reason == "open"  # perilaku run tunggal tidak berubah
    last = closed.trades[-1]
    assert last.exit_reason == "window_end"
    assert last.exit_at == _at(68)
    last_close = data.candles[(sc.SYMBOL, "1h")][67].close
    assert last.exit_price == last_close * (1 - D("0.0005"))  # slippage dibayar saat keluar
    assert closed.metrics.trades == held.metrics.trades + 1
    assert closed.metrics.fees > held.metrics.fees  # fee keluar ikut dibayar
    assert closed.metrics.end_equity < held.metrics.end_equity
    assert closed.equity[-1].at == _at(68)


def test_harness_closes_every_train_and_test_run_and_counts_it(tmp_path: Path) -> None:
    variants = _variants(tmp_path, "sizing.pct=1,2")
    data = _open_at_end()
    calls: list[BacktestOptions] = []

    def spy(
        strategy: Strategy, config: TaosConfig, data: BacktestData, options: BacktestOptions
    ) -> BacktestResult:
        calls.append(options)
        return run_backtest(strategy, config, data, options)

    plan = WalkForwardPlan(train=H * 24, test=H * 24)
    result = run_walkforward(variants, sc.config(), data, _options(20, 68), plan, ANY, run=spy)
    sweep = run_sweep(variants, sc.config(), data, _options(20, 68), ANY, run=spy)

    assert calls
    assert all(o.close_at_end for o in calls)
    assert result.windows[-1].window_end_closes == 1
    assert result.to_dict()["windows"][-1]["window_end_closes"] == 1  # type: ignore[index]
    assert sweep.rows[0].result.trades[-1].exit_reason == "window_end"


# --- M2: Sharpe OOS di atas grid harian penuh -------------------------------------------------


def _fake(points: list[tuple[datetime, str]]) -> BacktestResult:
    curve = tuple(EquityPoint(at, D(value)) for at, value in points)
    return BacktestResult(
        strategy="s", version="1.0.0", timeframe="1h", symbols=(sc.SYMBOL,),
        options=BacktestOptions(start=curve[0].at, end=curve[-1].at),
        metrics=compute_metrics(curve, [], fees=D(0)), buy_and_hold_pct=D(0), trades=(),
        equity=curve, rejections=(), signals=0, notes=(),
    )  # fmt: skip


def _window(index: int, start: datetime, oos: BacktestResult | None) -> WindowResult:
    window = Window(start - 3 * DAY, start, start + 3 * DAY)
    return WindowResult(index, window, 1, 1, () if oos else None, None, oos, D(0))


def test_filled_daily_returns_carries_equity_through_missing_days() -> None:
    t0 = sc.T0
    curve = [EquityPoint(t0, D(1000)), EquityPoint(t0 + DAY, D(1010)),
             EquityPoint(t0 + 4 * DAY, D(1020))]  # fmt: skip

    returns = filled_daily_returns(curve)

    assert returns == [D(1010) / D(1000) - 1, D(0), D(0), D(1020) / D(1010) - 1]


def test_a_flat_window_adds_zero_return_days_and_lowers_sharpe() -> None:
    t0 = sc.T0
    traded = _fake([(t0, "1000"), (t0 + DAY, "1010"), (t0 + 2 * DAY, "1005"),
                    (t0 + 3 * DAY, "1020")])  # fmt: skip
    first = _window(1, t0, traded)

    alone = oos_metrics(*stitch([first], D(1000)))
    curve, pnls, fees = stitch([first, _window(2, t0 + 3 * DAY, None)], D(1000))
    with_flat = oos_metrics(curve, pnls, fees)

    assert [p.at for p in curve[-3:]] == [t0 + 4 * DAY, t0 + 5 * DAY, t0 + 6 * DAY]
    returns = [D(1010) / 1000 - 1, D(1005) / 1010 - 1, D(1020) / 1005 - 1]
    assert alone.sharpe == sharpe_ratio(returns)
    assert with_flat.sharpe == sharpe_ratio([*returns, D(0), D(0), D(0)])
    assert alone.sharpe is not None
    assert with_flat.sharpe is not None
    assert with_flat.sharpe < alone.sharpe


# --- M3: jumlah trade minimum dalam seleksi ---------------------------------------------------


def _metrics(ret: str, trades: int) -> Metrics:
    return Metrics(
        start_equity=D(1000), end_equity=D(1000), net_return_pct=D(ret), max_drawdown_pct=D(1),
        sharpe=D(1), trades=trades, wins=trades, win_rate_pct=D(100), expectancy=D(1),
        fees=D(0), llm_cost=D(0), llm_cost_per_trade=None,
    )  # fmt: skip


def test_a_lucky_one_trade_set_is_never_chosen() -> None:
    lucky, steady = _metrics("40", trades=1), _metrics("3", trades=12)

    assert select_best([lucky, steady], Objective()) == 1  # bawaan: minimal 10 trade
    assert select_best([lucky, steady], Objective(min_trades=0)) == 0  # opt-out eksplisit
    assert select_best([lucky], Objective()) is None


def test_window_stays_flat_when_no_set_has_enough_train_trades(tmp_path: Path) -> None:
    variants = _variants(tmp_path, "sizing.pct=1,2")
    data = walk.data(walk.script(PLAN, total=92))
    plan = WalkForwardPlan(train=H * 48, test=H * 24)

    result = run_walkforward(variants, sc.config(), data, _options(20, 92), plan, Objective())

    [window] = result.windows
    assert window.chosen is None
    assert any("at least 10 train trades" in w for w in result.warnings)


def test_min_trades_must_not_be_negative() -> None:
    with pytest.raises(ValueError, match="min trades"):
        Objective(min_trades=-1)


# --- L5: kesalahan selain aturan lintas-field tidak boleh ditelan ------------------------------


def test_non_model_grid_errors_are_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = sc.strategy(tmp_path)

    def broken(*_a: object, **_kw: object) -> object:
        raise GridError("unexpected failure")

    monkeypatch.setattr(grid_module, "apply_params", broken)
    with pytest.raises(GridError, match="unexpected failure"):
        parse_grid(["stop.pct=5"], base.spec)


# --- L6: satu pool untuk semua jendela --------------------------------------------------------


def test_parallel_walkforward_is_identical_to_sequential(tmp_path: Path) -> None:
    variants = _variants(tmp_path, "sizing.pct=1,2")
    data = walk.data(walk.script(PLAN, total=92))
    plan = WalkForwardPlan(train=H * 24, test=H * 24)

    one = run_walkforward(variants, sc.config(), data, _options(20, 92), plan, ANY, jobs=1)
    two = run_walkforward(variants, sc.config(), data, _options(20, 92), plan, ANY, jobs=2)

    assert one.to_dict() == two.to_dict()


# --- L7: jendela tanpa candle dilewati, bukan menggagalkan semuanya ---------------------------


def test_window_without_candles_is_skipped_with_a_warning(tmp_path: Path) -> None:
    [base] = _variants(tmp_path)
    rows = walk.script([("win", 95)], total=116)
    holed = [c for c in rows if not _at(44) <= c.open_time < _at(68)]
    plan = WalkForwardPlan(train=H * 24, test=H * 24)

    result = run_walkforward((base,), sc.config(), walk.data(holed), _options(20, 116), plan, ANY)

    assert len(result.windows) == 3
    skipped = [w for w in result.windows if w.skipped_reason]
    assert [w.index for w in skipped] == [1, 2]
    assert any("window 1: skipped" in w for w in result.warnings)
    assert result.windows[2].out_of_sample is not None
    assert result.buy_and_hold_pct is not None


def test_gaps_between_out_of_sample_windows_count_as_zero_return_days() -> None:
    t0 = sc.T0
    first = _window(1, t0, _fake([(t0, "1000"), (t0 + DAY, "1010"), (t0 + 2 * DAY, "1005"),
                                  (t0 + 3 * DAY, "1020")]))  # fmt: skip
    later = t0 + 5 * DAY  # --step 5d, --test 3d: dua hari celah tanpa titik
    points = [(later, "1000"), (later + DAY, "1012"), (later + 2 * DAY, "1001"),
              (later + 3 * DAY, "1015")]  # fmt: skip
    second = _window(2, later, _fake(points))

    curve, pnls, fees = stitch([first, second], D(1000))
    metrics = oos_metrics(curve, pnls, fees)

    sparse = daily_returns(curve)
    filled = filled_daily_returns(curve)
    assert len(filled) == len(sparse) + 2
    assert filled[3:5] == [D(0), D(0)]
    assert metrics.sharpe == sharpe_ratio(filled)
    assert metrics.sharpe != sharpe_ratio(sparse)
