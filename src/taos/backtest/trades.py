"""Menyusun daftar trade backtest dari perubahan posisi di journal OMS dan fill paper venue."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
    long: bool = True


class TradeTracker:
    """Trade dibuka saat posisi menjadi long atau short (perps) dan selesai saat flat lagi.

    Fill baru juga diperiksa, sehingga entry dan stop di dalam satu fase (posisi tidak pernah
    terlihat terbuka) tetap tercatat sebagai trade (review #49).
    """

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
        self._realized: dict[str, Decimal] = {}
        self._seen: set[str] = set()
        self._cursor: datetime | None = None

    def observe(self) -> None:
        """Dipanggil setelah setiap fase simulasi."""
        entered = self._new_entries()
        for symbol in self._symbols:
            position = self._oms.journal.position(self._venue.name, symbol)
            qty = position.qty if position else _ZERO
            realized = position.realized_pnl if position else _ZERO
            before = self._realized.get(symbol, _ZERO)
            self._realized[symbol] = realized
            if symbol in self._open and qty == 0:
                opened = self._open.pop(symbol)
                self._closed.append(self._trade(symbol, opened, realized - opened.realized_before))
            elif symbol not in self._open and symbol in entered:
                at, side = entered[symbol]
                opened = _Open(at, before, long=side == "buy")
                if qty != 0:
                    self._open[symbol] = opened
                else:  # masuk dan keluar di fase yang sama
                    self._closed.append(self._trade(symbol, opened, realized - before))

    def _new_entries(self) -> dict[str, tuple[datetime, str]]:
        """Fill baru pertama per simbol: beli membuka long; di perps, jual saat flat membuka
        short. Fill penutup tidak salah dibaca sebagai entry karena simbolnya masih terbuka."""
        since = (self._cursor - _EPSILON) if self._cursor else datetime.fromtimestamp(0, tz=UTC)
        first: dict[str, tuple[datetime, str]] = {}
        for fill in self._venue.fetch_fills(since):
            if fill.venue_fill_id in self._seen:
                continue
            self._seen.add(fill.venue_fill_id)
            self._cursor = max(self._cursor or fill.at, fill.at)
            if fill.side == "buy" or self._venue.capabilities().perp:
                first.setdefault(fill.symbol, (fill.at, fill.side))
        return first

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
            still_open.append(self._trade(symbol, opened, realized + unrealized, still_open=True))
        return (*self._closed, *still_open)

    def fees(self) -> Decimal:
        fills = self._venue.fetch_fills(datetime.fromtimestamp(0, tz=UTC))
        return fees_in_quote(fills, self._venue.market_rules)

    def _trade(
        self, symbol: str, opened: _Open, pnl: Decimal, *, still_open: bool = False
    ) -> Trade:
        fills = [
            f for f in self._venue.fetch_fills(opened.entry_at - _EPSILON) if f.symbol == symbol
        ]
        rules = self._venue.market_rules(symbol)
        opening, closing = ("buy", "sell") if opened.long else ("sell", "buy")
        entries = [f for f in fills if f.side == opening]
        exits = [] if still_open else [f for f in fills if f.side == closing]
        net = sum((f.qty - (f.fee if f.fee_asset == rules.base else _ZERO) for f in entries),
                  _ZERO)  # fmt: skip
        return Trade(
            symbol=symbol,
            entry_at=opened.entry_at,
            entry_price=_vwap(entries) or _ZERO,
            qty=net,
            exit_at=exits[-1].at if exits else None,
            exit_price=_vwap(exits),
            exit_reason="open" if still_open else self._reason(exits),
            pnl=pnl,
            side="long" if opened.long else "short",
        )

    def _reason(self, sells: Sequence[Fill]) -> TradeExit:
        record = self._oms.journal.order_by_client_id(sells[-1].client_order_id) if sells else None
        return exit_reason(record.role, record.origin) if record else "forced"


def exit_reason(role: str, origin: str) -> TradeExit:
    """Penyebab keluar menurut order penutupnya: stop, sinyal strategi, atau paksa."""
    if role == "protective_stop" or origin == "guardian":
        return "stop"
    if origin == "agent":
        return "signal"
    return "forced"  # kill switch, panic, atau operator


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
