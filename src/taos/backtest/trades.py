"""Menyusun daftar trade backtest dari perubahan posisi di journal OMS dan fill paper venue."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from taos.backtest.results import Trade, TradeExit
from taos.domain.types import Fill, MarketRules
from taos.oms.oms import Oms
from taos.venues.paper import PaperVenue

_ZERO = Decimal(0)
_EPSILON = timedelta(microseconds=1)


@dataclass(frozen=True)
class _Open:
    entry_at: datetime
    realized_before: Decimal


class TradeTracker:
    def __init__(
        self,
        oms: Oms,
        venue: PaperVenue,
        clock: Callable[[], datetime],
        symbols: Sequence[str],
    ) -> None:
        self._oms = oms
        self._venue = venue
        self._clock = clock
        self._symbols = tuple(symbols)
        self._open: dict[str, _Open] = {}
        self._closed: list[Trade] = []

    def observe(self, reason: TradeExit) -> None:
        """Dipanggil setelah setiap fase; `reason` = penyebab bila posisi flat di fase itu."""
        for symbol in self._symbols:
            position = self._oms.journal.position(self._venue.name, symbol)
            qty = position.qty if position else _ZERO
            realized = position.realized_pnl if position else _ZERO
            if symbol not in self._open and qty > 0:
                self._open[symbol] = _Open(self._clock(), realized)
            elif symbol in self._open and qty <= 0:
                opened = self._open.pop(symbol)
                pnl = realized - opened.realized_before
                self._closed.append(self._trade(symbol, opened, reason, pnl))

    def trades(self, marks: Callable[[str], Decimal | None]) -> tuple[Trade, ...]:
        """Trade selesai ditambah posisi yang masih terbuka, dinilai di harga `marks`."""
        still_open: list[Trade] = []
        for symbol, opened in self._open.items():
            position = self._oms.journal.position(self._venue.name, symbol)
            price = marks(symbol)
            if position is None or price is None:
                continue
            unrealized = (price - position.avg_entry) * position.qty
            realized = position.realized_pnl - opened.realized_before
            still_open.append(self._trade(symbol, opened, "open", realized + unrealized))
        return (*self._closed, *still_open)

    def fees(self) -> Decimal:
        fills = self._venue.fetch_fills(datetime.min.replace(tzinfo=self._clock().tzinfo))
        return fees_in_quote(fills, self._venue.market_rules)

    def _trade(self, symbol: str, opened: _Open, reason: TradeExit, pnl: Decimal) -> Trade:
        fills = [
            f for f in self._venue.fetch_fills(opened.entry_at - _EPSILON) if f.symbol == symbol
        ]
        rules = self._venue.market_rules(symbol)
        buys = [f for f in fills if f.side == "buy"]
        sells = [f for f in fills if f.side == "sell"] if reason != "open" else []
        net = sum((f.qty - (f.fee if f.fee_asset == rules.base else _ZERO) for f in buys), _ZERO)
        return Trade(
            symbol=symbol,
            entry_at=opened.entry_at,
            entry_price=_vwap(buys) or _ZERO,
            qty=net,
            exit_at=sells[-1].at if sells else None,
            exit_price=_vwap(sells),
            exit_reason=reason,
            pnl=pnl,
        )


def _vwap(fills: Sequence[Fill]) -> Decimal | None:
    qty = sum((f.qty for f in fills), _ZERO)
    if qty <= 0:
        return None
    return sum((f.qty * f.price for f in fills), _ZERO) / qty


def fees_in_quote(fills: Iterable[Fill], rules_for: Callable[[str], MarketRules]) -> Decimal:
    """Total fee dalam mata uang quote; fee beli dalam base dinilai di harga fill-nya."""
    total = _ZERO
    for fill in fills:
        rules = rules_for(fill.symbol)
        total += fill.fee * fill.price if fill.fee_asset == rules.base else fill.fee
    return total
