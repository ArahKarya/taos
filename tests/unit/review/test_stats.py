from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.review.stats import summarize
from taos.review.trades import ClosedTrade

T0 = datetime(2026, 11, 10, tzinfo=UTC)


def _t(
    i: int, pnl: str, strategy: str | None = "a", r: str | None = None, hold: int = 60
) -> ClosedTrade:
    return ClosedTrade(
        id=f"t{i}", venue="paper", symbol="BTC/USDT", strategy=strategy, side="long",
        qty=Decimal(1), entry_price=Decimal(100), exit_price=Decimal(100) + Decimal(pnl),
        stop=None, opened_at=T0 + timedelta(hours=i),
        closed_at=T0 + timedelta(hours=i, minutes=hold), pnl=Decimal(pnl),
        r_multiple=Decimal(r) if r else None, exit_reason="close_agent",
    )  # fmt: skip


def test_empty_summary_is_zeroed_not_an_error() -> None:
    s = summarize([])
    assert s.count == 0
    assert s.win_rate_pct is None
    assert s.expectancy is None
    assert s.profit_factor is None
    assert s.worst is None
    assert s.by_strategy == ()


def test_aggregates() -> None:
    # kronologis: +10, -5, -5, +20, +10 (selesai urut i)
    trades = [_t(0, "10"), _t(1, "-5"), _t(2, "-5"), _t(3, "20"), _t(4, "10")]
    s = summarize(list(reversed(trades)))  # masukan terbaru dulu, seperti dari jurnal
    assert (s.count, s.wins, s.losses) == (5, 3, 2)
    assert s.win_rate_pct == Decimal(60)
    assert s.total_pnl == Decimal(30)
    assert s.expectancy == Decimal(6)
    assert s.profit_factor == Decimal(4)  # 40 / 10
    assert s.avg_win == Decimal(40) / 3
    assert s.avg_loss == Decimal(-5)
    assert s.worst is not None
    assert s.worst.pnl == Decimal(-5)
    assert (s.max_win_streak, s.max_loss_streak) == (2, 2)
    assert s.current_streak == 2
    assert s.avg_hold == timedelta(minutes=60)


def test_no_losses_means_no_profit_factor_and_current_loss_streak_negative() -> None:
    assert summarize([_t(0, "5"), _t(1, "3")]).profit_factor is None
    s = summarize([_t(1, "-3"), _t(0, "5")])
    assert s.current_streak == -1


def test_avg_r_only_over_known_stops() -> None:
    s = summarize([_t(0, "10", r="2"), _t(1, "-5", r="-1"), _t(2, "1")])
    assert s.avg_r == Decimal("0.5")
    assert summarize([_t(0, "1")]).avg_r is None


def test_per_strategy_breakdown_sorted_by_pnl() -> None:
    s = summarize([_t(0, "10", "a"), _t(1, "-5", "b"), _t(2, "-5", "b"), _t(3, "1", None)])
    rows = {r.name: r for r in s.by_strategy}
    assert [r.name for r in s.by_strategy] == ["a", "-", "b"]
    assert rows["b"].count == 2
    assert rows["b"].win_rate_pct == Decimal(0)
    assert rows["b"].total_pnl == Decimal(-10)
