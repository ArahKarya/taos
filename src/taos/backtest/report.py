"""Tampilan teks hasil backtest untuk terminal; `--json` memakai `BacktestResult.to_dict`."""

from datetime import datetime
from decimal import Decimal

from taos.backtest.results import BacktestResult, Trade

_MONEY = Decimal("0.01")
_PRICE = Decimal("0.0001")


def render(result: BacktestResult, quote: str) -> list[str]:
    m = result.metrics
    o = result.options
    lines = [
        f"Backtest {result.strategy} {result.version} · {result.timeframe} · "
        f"{', '.join(result.symbols)} · {_when(o.start)} → {_when(o.end)}",
        f"fee {o.fee_bps} bps · slippage {o.slippage_bps} bps · script part only",
        f"Return {_pct(m.net_return_pct)} "
        f"(buy & hold, fully invested: {_pct(result.buy_and_hold_pct)}) · "
        f"max drawdown {_pct(m.max_drawdown_pct)} · Sharpe {_num(m.sharpe)}",
        f"Equity {_q(m.start_equity)} → {_q(m.end_equity)} {quote} · fees {_q(m.fees)} {quote}",
        f"Trades: {m.trades} · win rate {_pct(m.win_rate_pct)} · "
        f"expectancy {_num(m.expectancy)} {quote}/trade",
        f"Signals: {result.signals} · rejected by Risk Engine: {len(result.rejections)}",
    ]
    lines.extend(_trade_line(t) for t in result.trades)
    for rejection in result.rejections[:10]:
        lines.append(f"  rejected {_when(rejection.at)} {rejection.symbol}: {rejection.reason}")
    lines.extend(f"Note: {note}" for note in result.notes)
    return lines


def _trade_line(trade: Trade) -> str:
    exit_part = (
        f"{_when(trade.exit_at)} @ {_p(trade.exit_price)}"
        if trade.exit_at is not None and trade.exit_price is not None
        else "still open"
    )
    return (
        f"  {trade.symbol} {trade.side} {_when(trade.entry_at)} @ {_p(trade.entry_price)}"
        f" → {exit_part}"
        f" · {trade.exit_reason} · pnl {_q(trade.pnl)}"
    )


def _when(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


def _q(value: Decimal) -> str:
    return format(value.quantize(_MONEY), "f")


def _p(value: Decimal | None) -> str:
    return "-" if value is None else format(value.quantize(_PRICE).normalize(), "f")


def _num(value: Decimal | None) -> str:
    return "n/a" if value is None else format(value.quantize(_MONEY), "f")


def _pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value.quantize(_MONEY)}%"
