"""F8 (B48): sweep parameter dan walk-forward — hanya out-of-sample yang menjadi kinerja."""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest.engine import run_backtest
from taos.backtest.grid import Variant, expand, format_params, parse_grid
from taos.backtest.harness import (
    MANY_COMBINATIONS,
    MIN_TRADES,
    HarnessError,
    Objective,
    WalkForwardPlan,
    plan_windows,
    run_sweep,
    run_walkforward,
    select_best,
    slice_data,
)
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult
from taos.config.schema import TaosConfig
from taos.eval.metrics import Metrics
from taos.marketdata.source import timeframe_delta
from taos.skills.loader import Strategy, parse_strategy
from tests.integration.backtest import scenario as sc
from tests.integration.backtest import walk

D = Decimal
H = sc.HOUR
# Dua siklus untung di train [20, 68), dua siklus rugi besar di test [68, 92).
PEEK_PLAN = [("win", 22), ("win", 40), ("loss", 70), ("loss", 80)]
SIZES = "sizing.pct=1,1.5,2"
ANY = Objective(min_trades=0)  # data berskrip kecil: batas trade minimum diuji di test_harness_bias


def _at(index: int) -> datetime:
    return sc.T0 + H * index


def _options(start: int, end: int) -> BacktestOptions:
    return BacktestOptions(start=_at(start), end=_at(end), slippage_bps=D(0))


def _variants(tmp_path: Path, *grid: str, mode: str = "script") -> tuple[Variant, ...]:
    base = sc.strategy(tmp_path, mode=mode)
    return expand(base, parse_grid(list(grid), base.spec))[0]


def _metrics(ret: str, dd: str = "1", sharpe: str | None = "1", exp: str | None = "1") -> Metrics:
    return Metrics(
        start_equity=D(1000), end_equity=D(1000), net_return_pct=D(ret), max_drawdown_pct=D(dd),
        sharpe=None if sharpe is None else D(sharpe), trades=10, wins=5, win_rate_pct=D(50),
        expectancy=None if exp is None else D(exp), fees=D(0), llm_cost=D(0),
        llm_cost_per_trade=None,
    )  # fmt: skip


# --- objektif ----------------------------------------------------------------------------------


def test_default_objective_is_return_under_a_drawdown_cap() -> None:
    candidates = [_metrics("5", dd="30"), _metrics("3", dd="10"), _metrics("1", dd="2")]

    assert select_best(candidates, Objective()) == 1  # 5% ditolak: drawdown 30% > 20%
    assert select_best(candidates, Objective(max_drawdown_pct=D(40))) == 0


def test_sharpe_and_expectancy_objectives() -> None:
    candidates = [_metrics("5", sharpe="0.5", exp="9"), _metrics("1", sharpe="2", exp=None)]

    assert select_best(candidates, Objective(name="sharpe")) == 1
    assert select_best(candidates, Objective(name="expectancy")) == 0


def test_no_eligible_candidate_and_ties() -> None:
    assert select_best([_metrics("5", dd="50")], Objective()) is None
    assert select_best([_metrics("1", sharpe=None)], Objective(name="sharpe")) is None
    assert select_best([_metrics("2"), _metrics("2")], Objective()) == 0  # urutan grid menang


def test_unknown_objective_is_refused() -> None:
    with pytest.raises(HarnessError, match="objective"):
        Objective(name="profit")  # type: ignore[arg-type]


# --- sweep -------------------------------------------------------------------------------------


def test_sweep_picks_the_best_parameter_set(tmp_path: Path) -> None:
    variants = _variants(tmp_path, SIZES)
    winning = walk.data(walk.script(PEEK_PLAN[:2], total=68))
    losing = walk.data(walk.script(PEEK_PLAN, total=92))

    up = run_sweep(variants, sc.config(), winning, _options(20, 68), ANY)
    down = run_sweep(variants, sc.config(), losing, _options(68, 92), ANY)

    assert up.best is not None
    assert down.best is not None
    assert format_params(up.rows[up.best].params) == "sizing.pct=2"
    assert format_params(down.rows[down.best].params) == "sizing.pct=1"
    assert [r.rank for r in up.ranked()] == [1, 2, 3]
    assert any("IN-SAMPLE" in w for w in up.warnings)


def test_sweep_warns_about_multiple_testing(tmp_path: Path) -> None:
    pcts = ",".join(str(n) for n in range(1, MANY_COMBINATIONS + 1))
    variants = _variants(tmp_path, f"stop.pct={pcts}")
    data = walk.data(walk.script(PEEK_PLAN[:1], total=30))

    result = run_sweep(variants, sc.config(), data, _options(20, 30), ANY)

    assert any("multiple-testing" in w for w in result.warnings)
    assert any(f"fewer than {MIN_TRADES} trades" in w for w in result.warnings)


def test_parallel_sweep_is_identical_to_sequential(tmp_path: Path) -> None:
    variants = _variants(tmp_path, SIZES)
    data = walk.data(walk.script(PEEK_PLAN, total=92))

    one = run_sweep(variants, sc.config(), data, _options(20, 92), ANY, jobs=1)
    two = run_sweep(variants, sc.config(), data, _options(20, 92), ANY, jobs=2)

    assert one.to_dict() == two.to_dict()


# --- jendela ----------------------------------------------------------------------------------


def test_plan_windows_rolls_by_step() -> None:
    plan = WalkForwardPlan(train=H * 24, test=H * 12, step=H * 12)

    windows = plan_windows(_at(0), _at(60), plan)

    assert [(w.train_start, w.train_end, w.test_end) for w in windows] == [
        (_at(0), _at(24), _at(36)),
        (_at(12), _at(36), _at(48)),
        (_at(24), _at(48), _at(60)),
    ]


def test_plan_windows_refuses_overlap_and_short_periods() -> None:
    with pytest.raises(HarnessError, match="step"):
        plan_windows(_at(0), _at(60), WalkForwardPlan(train=H * 24, test=H * 12, step=H * 6))
    with pytest.raises(HarnessError, match="too short"):
        plan_windows(_at(0), _at(30), WalkForwardPlan(train=H * 24, test=H * 12, step=H * 12))


def test_slice_data_drops_every_candle_closing_after_the_cut() -> None:
    data = walk.data(walk.script(PEEK_PLAN, total=92))

    sliced = slice_data(data, _at(68))

    [series] = sliced.candles.values()
    assert series[-1].open_time == _at(67)
    assert sliced.rules == data.rules


# --- walk-forward ------------------------------------------------------------------------------


def _spy(calls: list[tuple[BacktestOptions, datetime]]):  # type: ignore[no-untyped-def]
    def run(
        strategy: Strategy, config: TaosConfig, data: BacktestData, options: BacktestOptions
    ) -> BacktestResult:
        last_close = max(
            c.open_time + timeframe_delta(c.timeframe) for s in data.candles.values() for c in s
        )
        calls.append((options, last_close))
        return run_backtest(strategy, config, data, options)

    return run


def test_selection_never_uses_the_test_slice(tmp_path: Path) -> None:
    variants = _variants(tmp_path, SIZES)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 48, test=H * 24, step=H * 24)
    calls: list[tuple[BacktestOptions, datetime]] = []

    result = run_walkforward(
        variants, sc.config(), data, _options(20, 92), plan, ANY, run=_spy(calls)
    )
    peeking = run_sweep(variants, sc.config(), data, _options(20, 92), ANY)

    [window] = result.windows
    assert window.chosen is not None
    assert format_params(window.chosen) == "sizing.pct=2"  # terbaik di train saja
    # Kontrol: bila periode test ikut dinilai, pilihannya berubah (data ini membuktikan no-peek).
    assert peeking.best is not None
    assert format_params(peeking.rows[peeking.best].params) == "sizing.pct=1"
    # Setiap run (train dan test) hanya menerima candle yang sudah tutup sebelum akhir periodenya.
    assert len(calls) == 4
    assert all(last_close <= options.end for options, last_close in calls)
    assert all(options.end == _at(68) for options, _ in calls[:3])


def test_out_of_sample_curves_are_stitched_and_compounded(tmp_path: Path) -> None:
    candles = walk.script([("win", 30), ("win", 50), ("loss", 75)], total=92)
    data = walk.data(candles)
    [base] = _variants(tmp_path)
    plan = WalkForwardPlan(train=H * 24, test=H * 24, step=H * 24)

    result = run_walkforward((base,), sc.config(), data, _options(20, 92), plan, ANY)

    first = run_backtest(
        base.strategy, sc.config(), data, replace(_options(44, 68), close_at_end=True)
    )
    second = run_backtest(
        base.strategy, sc.config(), data, replace(_options(68, 92), close_at_end=True)
    )
    oos = result.out_of_sample
    assert len(result.windows) == 2
    assert oos.end_equity == second.metrics.end_equity * (first.metrics.end_equity / 1000)
    assert oos.trades == first.metrics.trades + second.metrics.trades == 2
    curve = result.equity
    assert curve[0].at == _at(44)
    assert curve[-1].at == _at(92)
    assert curve[len(first.equity) - 1].equity == first.metrics.end_equity  # tanpa loncatan
    bh = ((1 + first.buy_and_hold_pct / 100) * (1 + second.buy_and_hold_pct / 100) - 1) * 100  # type: ignore[operator]
    assert result.buy_and_hold_pct == bh


def test_window_without_eligible_parameters_stays_flat(tmp_path: Path) -> None:
    variants = _variants(tmp_path, SIZES)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 48, test=H * 24, step=H * 24)
    strict = Objective(max_drawdown_pct=D("0.0001"), min_trades=0)

    result = run_walkforward(variants, sc.config(), data, _options(20, 92), plan, strict)

    [window] = result.windows
    assert window.chosen is None
    assert window.out_of_sample is None
    assert result.out_of_sample.end_equity == 1000
    assert any("no parameter set met the objective" in w for w in result.warnings)


def test_walkforward_reports_diagnostics_and_small_sample_warnings(tmp_path: Path) -> None:
    variants = _variants(tmp_path, SIZES)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 48, test=H * 24, step=H * 24)

    result = run_walkforward(variants, sc.config(), data, _options(20, 92), plan, ANY)

    [window] = result.windows
    assert window.in_sample is not None
    assert window.in_sample.net_return_pct > 0 > result.out_of_sample.net_return_pct
    assert any(f"fewer than {MIN_TRADES}" in w for w in result.warnings)


def test_llm_strategy_is_evaluated_as_its_script_version(tmp_path: Path) -> None:
    variants = _variants(tmp_path, mode="llm_filter")
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 48, test=H * 24, step=H * 24)

    result = run_walkforward(variants, sc.config(), data, _options(20, 92), plan, ANY)

    assert result.decision_mode == "llm_filter"
    baselines = result.to_dict()["baselines"]
    assert isinstance(baselines, dict)
    assert baselines["script_version"] == {
        "evaluated": True,
        "note": result.script_note,
    }
    assert "only the script part" in result.script_note


def test_multi_symbol_portfolio_is_aggregated(tmp_path: Path) -> None:
    eth = "ETH/USDT"
    text = sc.SKILL.format(name="pair", mode="script").replace(
        "symbols: [BTC/USDT]", f"symbols: [BTC/USDT, {eth}]"
    )
    path = tmp_path / "pair" / "SKILL.md"
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")
    base = parse_strategy(text, path)
    btc = walk.script([("win", 30), ("win", 50)], total=92)
    eth_rows = tuple(replace(c, symbol=eth) for c in walk.script([("loss", 75)], total=92))
    data = BacktestData(
        {(sc.SYMBOL, "1h"): tuple(btc), (eth, "1h"): eth_rows},
        {sc.SYMBOL: sc.RULES, eth: replace(sc.RULES, symbol=eth, base="ETH")},
    )
    config = TaosConfig.model_validate(
        {"equity_allocation": "1000", "risk": {"allowlist": {"paper": [sc.SYMBOL, eth]}}}
    )
    plan = WalkForwardPlan(train=H * 24, test=H * 24, step=H * 24)

    result = run_walkforward(expand(base, ())[0], config, data, _options(20, 92), plan, ANY)

    symbols = {t.symbol for w in result.windows if w.out_of_sample for t in w.out_of_sample.trades}
    assert symbols == {sc.SYMBOL, eth}
    assert result.symbols == (sc.SYMBOL, eth)
