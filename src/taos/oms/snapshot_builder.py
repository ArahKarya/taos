"""Membangun `RiskSnapshot` dari journal, venue, dan market view (PRD 8.1).

Hanya kode yang mengisi snapshot; tidak ada nilai yang berasal dari LLM.
"""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from taos.config.schema import TaosConfig
from taos.domain.types import Balance, MarketRules, OrderBook, Position, PriceQuote
from taos.oms.journal import OmsJournal
from taos.oms.market import MarketView
from taos.oms.tx_fees import pending_tx_fees
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import ActiveOrder, RiskSnapshot, VenueKind
from taos.venues.base import Venue

_ZERO = Decimal(0)
_log = logging.getLogger("taos.oms")
LlmCostSource = Callable[[], tuple[Decimal, bool]]


def _no_llm_cost() -> tuple[Decimal, bool]:
    return _ZERO, False


@dataclass(frozen=True)
class Valuation:
    equity: Decimal
    realized: Decimal
    complete: bool = True  # setiap posisi terbuka dinilai dengan quote segar


class SnapshotBuilder:
    def __init__(  # noqa: PLR0913 - semua sumber snapshot disuntikkan secara eksplisit
        self,
        *,
        config: TaosConfig,
        venue: Venue,
        venue_kind: VenueKind,
        journal: OmsJournal,
        market: MarketView,
        killswitch: KillSwitchStore,
        fee_rate: Decimal,
        clock: Callable[[], datetime],
        llm_cost: LlmCostSource = _no_llm_cost,
        reconcile_max_age: timedelta | None = None,
    ) -> None:
        self._config = config
        self._venue = venue
        self._kind: VenueKind = venue_kind
        self._journal = journal
        self._market = market
        self._killswitch = killswitch
        self._fee_rate = fee_rate
        self._clock = clock
        self._llm_cost = llm_cost
        # Runtime: rekonsiliasi lama = tidak sehat (R5). Backtest/test: tanpa batas umur.
        self._reconcile_max_age = reconcile_max_age

    def market_quote(self, symbol: str) -> PriceQuote | None:
        return self._market.quote(symbol)

    @property
    def venue_kind(self) -> VenueKind:
        return self._kind

    @property
    def allocation(self) -> tuple[str, Decimal]:
        """(mata uang dasar, modal yang dialokasikan ke TAOS di profil ini)."""
        return self._config.base_currency, self._config.equity_allocation

    @property
    def max_price_age_s(self) -> int:
        return self._config.risk.max_price_age_s

    def symbols(self) -> tuple[str, ...]:
        return self._config.risk.allowlist.get(self._venue.name, ())

    def valuation(self) -> Valuation:
        """Paper: seluruh saldo dinilai di mid. Live (B23): alokasi profil + PnL TAOS, dibatasi
        nilai akun sebenarnya, sehingga saldo milik operator tidak ikut menentukan ukuran order."""
        quote_asset = self._config.base_currency
        positions = {p.symbol: p for p in self._journal.positions()}
        account = _ZERO
        for asset, balance in self._venue.balances().items():
            account += self._value(asset, balance, quote_asset, positions)
        realized = sum((p.realized_pnl for p in positions.values()), _ZERO)
        complete = all(self._fresh(p.symbol) for p in positions.values() if p.qty != 0)
        if self._venue.capabilities().perp:
            # Perps (F6): saldo hanya collateral; PnL posisi belum terealisasi ditambahkan.
            unrealized = self._unrealized(positions.values())
            return Valuation(equity=account + unrealized, realized=realized, complete=complete)
        if self._kind != "ccxt":
            return Valuation(equity=account, realized=realized, complete=complete)
        # Batas atas: nilai saldo milik TAOS saja (total dikurangi baseline operator, B22).
        external = self._journal.external_balances(self._venue.name) or {}
        owned = _ZERO
        for asset, balance in self._venue.balances().items():
            taos_total = max(balance.total - external.get(asset, _ZERO), _ZERO)
            owned += self._value(asset, Balance(asset, taos_total), quote_asset, positions)
        allocated = (
            self._config.equity_allocation
            + self._journal.realized_total(self._venue.name)
            + self._unrealized(positions.values())
        )
        return Valuation(equity=min(allocated, owned), realized=realized, complete=complete)

    def _unrealized(self, positions: Iterable[Position]) -> Decimal:
        total = _ZERO
        for position in positions:
            quote = self._market.quote(position.symbol)
            if position.qty != 0 and quote is not None:  # bertanda: short untung saat turun
                total += (quote.mid - position.avg_entry) * position.qty
        return total

    def _fresh(self, symbol: str) -> bool:
        quote = self._market.quote(symbol)
        if quote is None:
            return False
        age = (self._clock() - quote.source_ts).total_seconds()
        return age <= self._config.risk.max_price_age_s

    def build(self, *, cooldown_until: datetime | None) -> RiskSnapshot:
        now = self._clock()
        name = self._venue.name
        valuation = self.valuation()
        day_start, peak = self._journal.day_start_and_peak(now)
        llm_cost, unpriced, unknown = self._read_llm_cost()
        return RiskSnapshot(
            now=now,
            mode=self._config.mode,
            equity=valuation.equity,
            day_start_equity=day_start or valuation.equity,
            peak_equity=max(peak or valuation.equity, valuation.equity),
            venue_kinds={name: self._kind},
            capabilities={name: self._venue.capabilities()},
            market_rules=self._rules(),
            quotes=self._quotes(),
            books=self._books(),
            atr={s: v for s in self.symbols() if (v := self._market.atr(s)) is not None},
            balances=dict(self._venue.balances()),
            positions=tuple(self._journal.positions()),
            active_orders=tuple(self._active_orders()),
            reconciliation_ok={
                name: self._journal.reconciliation_ok(name, max_age=self._reconcile_max_age)
            },
            orders_last_minute=self._journal.count_opening_orders_since(now - timedelta(minutes=1)),
            orders_today=self._journal.count_opening_orders_since(now - timedelta(days=1)),
            llm_cost_today=llm_cost,
            llm_unpriced_today=unpriced,
            llm_cost_unknown=unknown,
            equity_complete=valuation.complete,
            # B56: fee tertunda hanya menahan order pembuka (R5), tidak menyentuh valuasi.
            pending_tx_fees={name: pending_tx_fees(self._journal.connection, name)},
            fee_rate=self._fee_rate,
            kill=self._killswitch.state(),
            cooldown_until=cooldown_until,
            venue_markets={name: self._config.venues[name].market}
            if name in self._config.venues
            else {},
        )

    def _read_llm_cost(self) -> tuple[Decimal, bool, bool]:
        # Ledger yang error hanya boleh memblokir order pembuka (R17), bukan exit (review #51).
        try:
            cost, unpriced = self._llm_cost()
        except Exception:
            _log.exception("reading LLM cost ledger failed")
            return _ZERO, False, True
        return cost, unpriced, False

    def _value(
        self, asset: str, balance: Balance, quote_asset: str, positions: dict[str, Position]
    ) -> Decimal:
        if asset == quote_asset:
            return balance.total
        symbol = f"{asset}/{quote_asset}"
        quote = self._market.quote(symbol)
        if quote is not None:
            return balance.total * quote.mid
        position = positions.get(symbol)
        return balance.total * (position.avg_entry if position else _ZERO)

    def _rules(self) -> dict[str, MarketRules]:
        rules: dict[str, MarketRules] = {}
        for symbol in self.symbols():
            try:
                rules[symbol] = self._venue.market_rules(symbol)
            except (KeyError, LookupError):
                continue  # tanpa aturan pasar R6 akan menolak (fail-closed)
        return rules

    def _quotes(self) -> dict[str, PriceQuote]:
        return {s: q for s in self.symbols() if (q := self._market.quote(s)) is not None}

    def _books(self) -> dict[str, OrderBook]:
        return {s: b for s in self.symbols() if (b := self._market.book(s)) is not None}

    def _active_orders(self) -> list[ActiveOrder]:
        orders: list[ActiveOrder] = []
        for record in self._journal.active_orders(self._venue.name):
            if record.reduce_only and record.status == "SUBMITTING":
                # Pengurang yang belum pasti sampai di venue tidak memakan kapasitas penutupan:
                # di spot, venue sendiri menolak jual melebihi saldo, dan stop yang benar-benar
                # ada mengunci saldo base. Tanpa ini, stop yang gagal tak pasti bisa memblokir
                # penutupan darurat selamanya (ditemukan property test invarian 8).
                continue
            price = record.price_ref or record.limit_price or record.trigger_price
            if price is None:
                # Melewatkan order ini akan mengecilkan exposure; lebih baik gagal (fail-closed).
                raise RuntimeError(f"active order {record.client_order_id} has no reference price")
            orders.append(
                ActiveOrder(
                    venue=record.venue,
                    symbol=record.symbol,
                    side=record.side,
                    remaining_qty=record.remaining,
                    price=price,
                    reduce_only=record.reduce_only,
                )
            )
        return orders
