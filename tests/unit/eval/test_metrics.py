"""Metrik evaluasi (F2-10) dicocokkan dengan kasus kecil yang dihitung manual."""

import statistics
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.eval.metrics import EquityPoint, compute_metrics, daily_returns, max_drawdown_pct

D = Decimal
DAY = datetime(2026, 1, 1, tzinfo=UTC)


def _curve(*values: str) -> list[EquityPoint]:
    """Titik awal di 00:00 hari pertama, lalu satu titik di 23:00 setiap hari."""
    start = [EquityPoint(DAY, D(values[0]))]
    return start + [
        EquityPoint(DAY + timedelta(days=i, hours=23), D(v)) for i, v in enumerate(values[1:])
    ]


CURVE = _curve("1000", "1100", "990", "1045")


def test_max_drawdown_is_largest_drop_from_running_peak() -> None:
    # Puncak 1100 -> lembah 990 = 10%; kenaikan setelahnya tidak menghapus drawdown.
    assert max_drawdown_pct(CURVE) == D(10)
    assert max_drawdown_pct(_curve("1000", "1010", "1020")) == 0


def test_daily_returns_use_last_equity_of_each_utc_day() -> None:
    intraday = [*CURVE[:2], EquityPoint(DAY + timedelta(hours=23, minutes=30), D(1200))]
    assert daily_returns(intraday) == [D("0.2")]
    assert daily_returns(CURVE) == [D("0.1"), D(990) / D(1100) - 1, D(1045) / D(990) - 1]


def test_metrics_match_hand_calculation() -> None:
    metrics = compute_metrics(CURVE, [D(10), D(-5), D(7), D(-2)], fees=D(3), llm_cost=D(5))

    assert metrics.start_equity == D(1000)
    assert metrics.end_equity == D(1045)
    # (1045 - 5 biaya LLM - 1000) / 1000
    assert metrics.net_return_pct == D(4)
    assert metrics.max_drawdown_pct == D(10)
    assert metrics.trades == 4
    assert metrics.wins == 2
    assert metrics.win_rate_pct == D(50)
    assert metrics.expectancy == D("2.5")
    assert metrics.fees == D(3)
    assert metrics.llm_cost == D(5)
    assert metrics.llm_cost_per_trade == D("1.25")
    returns = daily_returns(CURVE)
    expected = statistics.mean(returns) / statistics.stdev(returns) * D(365).sqrt()
    assert metrics.sharpe == pytest.approx(expected, rel=D("1e-20"))


def test_metrics_without_trades_or_variance_have_no_ratios() -> None:
    flat = compute_metrics(_curve("1000", "1000"), [], fees=D(0))

    assert flat.trades == 0
    assert flat.win_rate_pct is None
    assert flat.expectancy is None
    assert flat.llm_cost_per_trade is None
    assert flat.sharpe is None  # satu return harian: simpangan baku tidak terdefinisi
    assert flat.net_return_pct == 0


def test_metrics_need_a_curve() -> None:
    with pytest.raises(ValueError, match="equity curve"):
        compute_metrics([], [], fees=D(0))


def test_points_stamped_at_midnight_close_belong_to_the_day_before() -> None:
    # Candle 1h yang tutup tepat 00:00 adalah bagian hari sebelumnya, bukan hari baru (review #49).
    hourly = [EquityPoint(DAY + timedelta(hours=h), D(1000 + h)) for h in range(49)]

    assert len(daily_returns(hourly)) == 2
