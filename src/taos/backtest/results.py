"""Hasil backtest: trade, penolakan Risk Engine, kurva ekuitas, metrik, dan bentuk JSON-nya."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from taos.domain.types import Candle, MarketRules
from taos.eval.metrics import EquityPoint, Metrics

TradeExit = str  # "stop", "signal", "forced" (kill/panic), "window_end", atau "open"
WINDOW_END: TradeExit = "window_end"  # ditutup paksa harness di akhir periode


@dataclass(frozen=True)
class BacktestData:
    candles: Mapping[tuple[str, str], tuple[Candle, ...]]  # (simbol, timeframe) -> urut waktu
    rules: Mapping[str, MarketRules]


@dataclass(frozen=True)
class BacktestOptions:
    start: datetime
    end: datetime
    fee_bps: Decimal = Decimal(10)
    slippage_bps: Decimal = Decimal(5)
    # Harness (F8): posisi yang masih terbuka ditutup di close candle terakhir dengan fee dan
    # slippage, agar periode yang dinilai tidak memamerkan untung yang belum pernah dibayar.
    close_at_end: bool = False


@dataclass(frozen=True)
class Trade:
    symbol: str
    entry_at: datetime
    entry_price: Decimal  # VWAP fill beli (sebelum fee)
    qty: Decimal  # qty bersih yang diterima setelah fee beli
    exit_at: datetime | None
    exit_price: Decimal | None  # VWAP fill jual; None jika masih terbuka
    exit_reason: TradeExit
    pnl: Decimal  # terealisasi setelah fee; untuk posisi terbuka: dinilai di close terakhir
    side: Literal["long", "short"] = "long"  # perps (F6): short dibuka dengan jual


@dataclass(frozen=True)
class Rejection:
    at: datetime
    symbol: str
    reason: str


@dataclass(frozen=True)
class BacktestResult:
    strategy: str
    version: str
    timeframe: str
    symbols: tuple[str, ...]
    options: BacktestOptions
    metrics: Metrics
    buy_and_hold_pct: Decimal | None
    trades: tuple[Trade, ...]
    equity: tuple[EquityPoint, ...]
    rejections: tuple[Rejection, ...]
    signals: int
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Bentuk `--json`: Decimal sebagai string agar presisi tidak hilang."""
        m = self.metrics
        return {
            "strategy": self.strategy,
            "version": self.version,
            "timeframe": self.timeframe,
            "symbols": list(self.symbols),
            "from": self.options.start.isoformat(),
            "to": self.options.end.isoformat(),
            "fee_bps": _s(self.options.fee_bps),
            "slippage_bps": _s(self.options.slippage_bps),
            "metrics": metrics_dict(m),
            "buy_and_hold_pct": _s(self.buy_and_hold_pct),
            "buy_and_hold_basis": "fully invested, equal weight per symbol",
            "signals": self.signals,
            "trades": [_trade(t) for t in self.trades],
            "rejections": [
                {"at": r.at.isoformat(), "symbol": r.symbol, "reason": r.reason}
                for r in self.rejections
            ],
            "notes": list(self.notes),
        }


def metrics_dict(m: Metrics) -> dict[str, object]:
    return {
        "start_equity": _s(m.start_equity),
        "end_equity": _s(m.end_equity),
        "net_return_pct": _s(m.net_return_pct),
        "max_drawdown_pct": _s(m.max_drawdown_pct),
        "sharpe": _s(m.sharpe),
        "trades": m.trades,
        "wins": m.wins,
        "win_rate_pct": _s(m.win_rate_pct),
        "expectancy": _s(m.expectancy),
        "fees": _s(m.fees),
        "llm_cost": _s(m.llm_cost),
    }


def _trade(trade: Trade) -> dict[str, object]:
    return {
        "symbol": trade.symbol,
        "side": trade.side,
        "entry_at": trade.entry_at.isoformat(),
        "entry_price": _s(trade.entry_price),
        "qty": _s(trade.qty),
        "exit_at": trade.exit_at.isoformat() if trade.exit_at else None,
        "exit_price": _s(trade.exit_price),
        "exit_reason": trade.exit_reason,
        "pnl": _s(trade.pnl),
    }


def decimal_str(value: Decimal | None) -> str | None:
    """Decimal sebagai string tanpa notasi ilmiah; JSON tidak boleh kehilangan presisi."""
    return None if value is None else format(value, "f")


_s = decimal_str
