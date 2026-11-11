"""Diagnostik walk-forward (F8, B48): degradasi in-sample → out-of-sample, stabilitas pilihan, dan
kepekaan tetangga grid. Semuanya diagnostik berlabel, bukan kinerja."""

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from taos.backtest.grid import Variant, expand, format_params, parse_grid
from taos.backtest.harness import Objective, WalkForwardPlan, run_walkforward
from taos.backtest.harness_diag import (
    SPIKE_RATIO,
    Neighbour,
    Robustness,
    changes,
    neighbours_of,
    rank_scores,
)
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult
from taos.config.schema import TaosConfig
from taos.eval.metrics import EquityPoint, compute_metrics
from taos.skills.loader import Strategy
from tests.integration.backtest import scenario as sc
from tests.integration.backtest import walk

D = Decimal
H = sc.HOUR
ANY = Objective(min_trades=0)
PEEK_PLAN = [("win", 22), ("win", 40), ("loss", 70), ("loss", 80)]


def _at(index: int) -> datetime:
    return sc.T0 + H * index


def _variants(tmp_path: Path, *grid: str) -> tuple[Variant, ...]:
    base = sc.strategy(tmp_path)
    return expand(base, parse_grid(list(grid), base.spec))[0]


def _result(options: BacktestOptions, ret_pct: str) -> BacktestResult:
    end = D(1000) * (1 + D(ret_pct) / 100)
    curve = (EquityPoint(options.start, D(1000)), EquityPoint(options.end, end))
    return BacktestResult(
        strategy="s", version="1.0.0", timeframe="1h", symbols=(sc.SYMBOL,), options=options,
        metrics=compute_metrics(curve, [end - 1000], fees=D(0)), buy_and_hold_pct=D(0),
        trades=(), equity=curve, rejections=(), signals=0, notes=(),
    )  # fmt: skip


def _scripted(returns: dict[tuple[datetime, str], str]):  # type: ignore[no-untyped-def]
    """Return per (awal periode, sizing.pct); default 0. Tidak memutar candle sama sekali."""

    def run(
        strategy: Strategy, config: TaosConfig, data: BacktestData, options: BacktestOptions
    ) -> BacktestResult:
        sizing = str(strategy.spec.model_dump()["sizing"]["pct"])
        return _result(options, returns.get((options.start, sizing), "0"))

    return run


# --- unit -------------------------------------------------------------------------------------


def test_rank_scores_follows_the_selection_order() -> None:
    assert rank_scores([D(1), None, D(3), D(3)]) == [3, None, 1, 2]
    assert rank_scores([]) == []


def test_neighbours_are_one_grid_step_away_on_one_axis(tmp_path: Path) -> None:
    variants = _variants(tmp_path, "sizing.pct=1,1.5,2", "stop.pct=5,10")
    params = [format_params(v.params) for v in variants]
    chosen = params.index("sizing.pct=2 stop.pct=10")

    found = {params[i] for i in neighbours_of(chosen, variants)}

    assert found == {"sizing.pct=1.5 stop.pct=10", "sizing.pct=2 stop.pct=5"}
    assert neighbours_of(0, _variants(tmp_path)) == []  # tanpa grid: tidak ada tetangga


def test_lone_spike_threshold() -> None:
    def robust(*scores: str | None) -> Robustness:
        return Robustness(1, D(10), tuple(
            Neighbour((("p", str(i)),), None, None if s is None else D(s))
            for i, s in enumerate(scores)
        ))  # fmt: skip

    assert D("0.5") == SPIKE_RATIO
    assert robust("2", "3").lone_spike()  # tetangga < 50% skor terpilih
    assert not robust("6", "3").lone_spike()  # separuh tetangga >= 50%: bukan puncak tunggal
    assert robust("5", None, None).lone_spike()  # tetangga tidak layak dihitung jelek
    assert not robust().lone_spike()  # tanpa tetangga tidak ada yang dibandingkan
    assert not Robustness(1, D(-1), robust("-5").neighbours).lone_spike()  # skor <= 0


def test_changes_counts_transitions_between_chosen_sets() -> None:
    a, b = (("x", "1"),), (("x", "2"),)

    assert changes([a, None, a, b, b, a]) == (2, 4)  # jendela flat tidak dibandingkan
    assert changes([a]) == (0, 0)


# --- walk-forward -----------------------------------------------------------------------------


def test_walkforward_reports_neighbours_ratio_and_spike_warning(tmp_path: Path) -> None:
    variants = _variants(tmp_path, "sizing.pct=1,1.5,2")
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 24, test=H * 24)
    run = _scripted({
        (_at(20), "2"): "10", (_at(20), "1.5"): "1", (_at(20), "1"): "1",  # puncak tunggal
        # [44, 68): test jendela 1 (set 2 -> 2%) sekaligus train jendela 2 (set 1 terbaik).
        (_at(44), "1"): "4", (_at(44), "1.5"): "3", (_at(44), "2"): "2",
    })  # fmt: skip
    options = BacktestOptions(start=_at(20), end=_at(92), slippage_bps=D(0))

    result = run_walkforward(variants, sc.config(), data, options, plan, ANY, run=run)

    first, second = result.windows
    assert first.robustness is not None
    assert (first.robustness.rank, first.robustness.score) == (1, D(10))
    [neighbour] = first.robustness.neighbours
    # Seri dengan sizing.pct=1 (skor 1): urutan grid menang, jadi 1.5 di peringkat 3.
    assert (format_params(neighbour.params), neighbour.rank) == ("sizing.pct=1.5", 3)
    assert first.robustness.lone_spike()
    diagnostic = first.to_dict()["diagnostic"]
    assert isinstance(diagnostic, dict)
    assert diagnostic["lone_spike"] is True
    # Per hari: train 10%/1 hari, test 2%/1 hari -> rasio 0.2.
    assert D(str(diagnostic["return_per_day_ratio"])) == D("0.2")
    assert any("window 1: lone spike" in w for w in result.warnings)
    assert second.chosen is not None
    assert format_params(second.chosen) == "sizing.pct=1"
    assert second.robustness is not None
    assert not second.robustness.lone_spike()
    stability = result.to_dict()["diagnostics"]
    assert stability == {
        "label": "diagnostic, not performance",
        "chosen_set_changes": 1,
        "window_transitions": 1,
        "lone_spike_windows": [1],
        "spike_ratio": "0.5",
    }
    assert any("chosen set changed in 1 of 1" in w for w in result.warnings)


def test_ratio_is_none_when_in_sample_did_not_gain(tmp_path: Path) -> None:
    [base] = _variants(tmp_path)
    data = walk.data(walk.script(PEEK_PLAN, total=92))
    plan = WalkForwardPlan(train=H * 24, test=H * 24, step=H * 48)
    run = _scripted({})
    options = BacktestOptions(start=_at(20), end=_at(68), slippage_bps=D(0))

    result = run_walkforward((base,), sc.config(), data, options, plan, ANY, run=run)

    [window] = result.windows
    assert window.degradation() is None
    assert window.window.test_end - window.window.train_end == timedelta(hours=24)
