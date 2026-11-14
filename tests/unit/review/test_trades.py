from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from taos.review.trades import load_closed_trades
from tests.unit.review.seed import add_trade, open_trades


def test_loads_entry_exit_pnl_r_hold_strategy_and_reason(tmp_path: Path) -> None:
    conn = open_trades(tmp_path)
    add_trade(conn, entry="100", exit_price="110", pnl="10", stop="95", held_min=90)
    [trade] = load_closed_trades(conn, limit=10)
    assert trade.symbol == "BTC/USDT"
    assert trade.side == "long"
    assert trade.strategy == "ema-trend"
    assert (trade.entry_price, trade.exit_price) == (Decimal(100), Decimal(110))
    assert trade.pnl == Decimal(10)
    assert trade.r_multiple == Decimal(2)  # risiko 5 per unit, untung 10
    assert trade.hold == timedelta(minutes=90)
    assert trade.exit_reason == "close_agent"


def test_unknown_stop_means_no_r_multiple(tmp_path: Path) -> None:
    conn = open_trades(tmp_path)
    add_trade(conn, stop=None)
    [trade] = load_closed_trades(conn, limit=10)
    assert trade.stop is None
    assert trade.r_multiple is None


def test_exit_reason_comes_from_the_closing_order(tmp_path: Path) -> None:
    conn = open_trades(tmp_path)
    add_trade(conn, opened_min=0, exit_role="protective_stop", exit_origin="guardian")
    add_trade(conn, opened_min=200, exit_role="take_profit")
    add_trade(conn, opened_min=400, exit_role="close", exit_origin="operator")
    reasons = [t.exit_reason for t in load_closed_trades(conn, limit=10)]
    assert reasons == ["close_operator", "take_profit", "stop"]  # terbaru dulu


def test_short_trade_side_and_r(tmp_path: Path) -> None:
    conn = open_trades(tmp_path)
    add_trade(conn, side="sell", entry="100", exit_price="90", pnl="10", stop="105")
    [trade] = load_closed_trades(conn, limit=10)
    assert trade.side == "short"
    assert trade.r_multiple == Decimal(2)


def test_open_trades_excluded_and_limit_applies(tmp_path: Path) -> None:
    conn = open_trades(tmp_path)
    for i in range(5):
        add_trade(conn, opened_min=i * 100)
    add_trade(conn, closed=False, opened_min=900)
    assert len(load_closed_trades(conn, limit=3)) == 3
    assert len(load_closed_trades(conn, limit=50)) == 5


def test_empty_journal(tmp_path: Path) -> None:
    assert load_closed_trades(open_trades(tmp_path), limit=10) == []


def test_trade_without_strategy(tmp_path: Path) -> None:
    conn = open_trades(tmp_path)
    add_trade(conn, name=None)
    [trade] = load_closed_trades(conn, limit=10)
    assert trade.strategy is None
