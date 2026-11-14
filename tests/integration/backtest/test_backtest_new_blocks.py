"""Backtest blok baru: sinyal donchian_breakout, sizing vol_target, dan regime funding (tanpa data
funding historis: fail-closed di perps, ditolak di spot)."""

from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest.engine import BacktestData, BacktestError, BacktestOptions, run_backtest
from taos.config.schema import TaosConfig
from taos.domain.types import Candle
from taos.skills.loader import parse_strategy
from tests.integration.backtest import scenario as sc

D = Decimal
CANDLES_AFTER_WARMUP = [
    sc.bar(20, "100", "103", "99.5", "102"),  # close menembus high 2 candle: bullish
    sc.bar(21, "102", "103", "101", "102"),  # masuk di open 102
    sc.bar(22, "102", "103", "101", "102"),
    sc.bar(23, "102", "103", "101", "102"),
]


def _config(market: str = "spot") -> TaosConfig:
    return TaosConfig.model_validate({
        "equity_allocation": "1000",
        "venues": {"paper": {"type": "paper", "market": market}},
        "risk": {"allowlist": {"paper": [sc.SYMBOL]}},
    })  # fmt: skip


def _run(
    tmp_path: Path, *, signals: str, sizing: str = "type: fixed_pct\n  pct: 1", market: str = "spot"
):  # type: ignore[no-untyped-def]
    text = sc.SKILL.format(name="tiny-new", mode="script")
    text = text.replace("  - type: breakout\n    lookback: 2\n", signals)
    text = text.replace("  type: fixed_pct\n  pct: 1", "  " + sizing)
    path = tmp_path / "tiny-new" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    candles: list[Candle] = [*sc.flat(sc.WARMUP), *CANDLES_AFTER_WARMUP]
    options = BacktestOptions(
        start=sc.START, end=candles[-1].open_time + sc.HOUR, slippage_bps=D(0)
    )
    data = BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})
    return run_backtest(parse_strategy(text, path), _config(market), data, options)


DONCHIAN = "  - type: donchian_breakout\n    entry_lookback: 2\n    exit_lookback: 2\n"


def test_donchian_breakout_enters_through_the_same_engine(tmp_path: Path) -> None:
    result = _run(tmp_path, signals=DONCHIAN)

    [trade] = result.trades
    assert trade.entry_price == D(102)


def test_vol_target_sizing_runs_in_backtest_and_is_capped(tmp_path: Path) -> None:
    sizing = "type: vol_target\n  target_pct: 1\n  max_pct: 5\n  period: 3"
    result = _run(tmp_path, signals=DONCHIAN, sizing=sizing)

    [trade] = result.trades
    assert trade.qty * trade.entry_price <= D(1000) * D(5) / 100  # plafon max_pct (+ margin fee)


FUNDING = (
    "  - type: regime\n    funding_max_pct_hour: 0.01\n"
    "  - type: donchian_breakout\n    entry_lookback: 2\n    exit_lookback: 2\n"
)


def test_funding_regime_without_history_opens_nothing_on_perps(tmp_path: Path) -> None:
    result = _run(tmp_path, signals=FUNDING, market="perp")

    assert result.trades == ()
    assert any("funding_max_pct_hour" in note and "fail-closed" in note for note in result.notes)


def test_funding_regime_is_refused_on_spot(tmp_path: Path) -> None:
    with pytest.raises(BacktestError, match="funding"):
        _run(tmp_path, signals=FUNDING, market="spot")
