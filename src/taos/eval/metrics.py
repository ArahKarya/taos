"""Metrik evaluasi strategi (FR-EVAL-02). Fungsi murni atas kurva ekuitas dan PnL per trade.

Dipakai backtest (F2-9) dan `taos report` (F2-10). Semua Decimal: hasil yang sama untuk masukan
yang sama, tanpa galat float.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
# Crypto diperdagangkan setiap hari, jadi Sharpe tahunan memakai 365 hari, bukan 252.
DAYS_PER_YEAR = Decimal(365)
_TICK = timedelta(microseconds=1)


@dataclass(frozen=True)
class EquityPoint:
    at: datetime
    equity: Decimal


@dataclass(frozen=True)
class Metrics:
    start_equity: Decimal
    end_equity: Decimal
    net_return_pct: Decimal
    max_drawdown_pct: Decimal
    sharpe: Decimal | None
    trades: int
    wins: int
    win_rate_pct: Decimal | None
    expectancy: Decimal | None
    fees: Decimal
    llm_cost: Decimal
    llm_cost_per_trade: Decimal | None


def max_drawdown_pct(curve: Sequence[EquityPoint]) -> Decimal:
    """Penurunan terbesar dari puncak berjalan, dalam persen puncak."""
    peak = _ZERO
    worst = _ZERO
    for point in curve:
        peak = max(peak, point.equity)
        if peak > 0:
            worst = max(worst, (peak - point.equity) / peak * _HUNDRED)
    return worst


def daily_returns(curve: Sequence[EquityPoint]) -> list[Decimal]:
    """Return harian dari ekuitas terakhir setiap hari UTC; hari pertama relatif ke titik awal."""
    if not curve:
        return []
    closes: dict[object, Decimal] = {}
    for point in curve[1:]:
        # Titik dicap di waktu tutup candle: yang tutup tepat 00:00 milik hari sebelumnya.
        closes[(point.at - _TICK).date()] = point.equity
    returns: list[Decimal] = []
    previous = curve[0].equity
    for equity in closes.values():
        if previous > 0:
            returns.append(equity / previous - 1)
        previous = equity
    return returns


def filled_daily_returns(curve: Sequence[EquityPoint]) -> list[Decimal]:
    """Seperti `daily_returns`, tetapi setiap hari UTC tanpa titik ikut dihitung dengan ekuitas
    hari sebelumnya (return nol). Hari tanpa titik (jendela flat, celah) tidak boleh hilang dari
    sampel: membuangnya membuat Sharpe tampak lebih tinggi dari yang dialami modal."""
    closes: dict[date, Decimal] = {}
    for point in curve[1:]:
        closes[(point.at - _TICK).date()] = point.equity
    if not closes:
        return []
    returns: list[Decimal] = []
    previous = curve[0].equity
    day, last = min(closes), max(closes)
    while day <= last:
        equity = closes.get(day, previous)
        if previous > 0:
            returns.append(equity / previous - 1)
        previous = equity
        day += timedelta(days=1)
    return returns


def sharpe_ratio(returns: Sequence[Decimal]) -> Decimal | None:
    """Sharpe tahunan dari return harian (tanpa suku bunga bebas risiko)."""
    if len(returns) < 2:
        return None
    deviation = statistics.stdev(returns)
    if deviation == 0:
        return None
    return statistics.mean(returns) / deviation * DAYS_PER_YEAR.sqrt()


def buy_and_hold_pct(
    prices: Sequence[tuple[Decimal, Decimal]], *, fee_rate: Decimal, slippage: Decimal = _ZERO
) -> Decimal | None:
    """Baseline FR-EVAL-01: beli di harga awal, jual di harga akhir, bobot sama per aset.

    `prices` = (harga awal, harga akhir) per aset; fee dan slippage dikenakan di kedua sisi.
    """
    returns = [
        ((end * (1 - slippage)) / (start * (1 + slippage)) * (1 - fee_rate) ** 2 - 1) * _HUNDRED
        for start, end in prices
        if start > 0
    ]
    return sum(returns, _ZERO) / len(returns) if returns else None


def compute_metrics(
    curve: Sequence[EquityPoint],
    trade_pnls: Sequence[Decimal],
    *,
    fees: Decimal,
    llm_cost: Decimal = _ZERO,
) -> Metrics:
    """Return bersih sudah dikurangi fee (di ekuitas) dan biaya LLM."""
    if not curve:
        raise ValueError("metrics need a non-empty equity curve")
    start, end = curve[0].equity, curve[-1].equity
    count = len(trade_pnls)
    wins = sum(1 for pnl in trade_pnls if pnl > 0)
    return Metrics(
        start_equity=start,
        end_equity=end,
        net_return_pct=(end - llm_cost - start) / start * _HUNDRED if start > 0 else _ZERO,
        max_drawdown_pct=max_drawdown_pct(curve),
        sharpe=sharpe_ratio(daily_returns(curve)),
        trades=count,
        wins=wins,
        win_rate_pct=Decimal(wins) / count * _HUNDRED if count else None,
        expectancy=sum(trade_pnls, _ZERO) / count if count else None,
        fees=fees,
        llm_cost=llm_cost,
        llm_cost_per_trade=llm_cost / count if count else None,
    )
