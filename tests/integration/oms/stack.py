"""Perakitan OMS lengkap untuk test: trades.db, paper venue, Risk Engine, guardian, jam palsu."""

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from taos.config.loader import config_hash
from taos.config.schema import TaosConfig
from taos.domain.types import MarketRules, OrderBook, OrderIntent, PriceQuote
from taos.journal import db
from taos.marketdata.feed import StaticFeed
from taos.oms.guardian import StopGuardian
from taos.oms.journal import OmsJournal
from taos.oms.market import StaticMarket
from taos.oms.oms import Oms
from taos.oms.reconcile import reconcile
from taos.oms.snapshot_builder import SnapshotBuilder
from taos.risk.engine import RiskEngine
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import RiskLimits, VenueKind
from taos.venues.base import OrderRequest, VenueCapabilities, VenueError
from taos.venues.paper import PaperVenue
from taos.venues.paper_perp import PaperPerpVenue

D = Decimal
T0 = datetime(2026, 11, 4, 3, 0, tzinfo=UTC)
SYMBOL = "BTC/USDT"
RULES = MarketRules(SYMBOL, "BTC", "USDT", D("0.01"), D("0.00001"), D("0.00001"), D(5))


@dataclass
class Clock:
    now: datetime = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class Book:
    """Sumber book paper venue sekaligus MarketView untuk risk: satu harga untuk semuanya."""

    clock: Clock
    bid: Decimal = Decimal("99.99")
    ask: Decimal = Decimal("100.01")
    depth: Decimal = Decimal(100)
    frozen_at: datetime | None = None
    funding: Decimal = Decimal(0)  # perps (F6): rate funding per jam
    venue = "binance"

    def funding_rate(self, symbol: str) -> Decimal:
        del symbol
        return self.funding

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        del symbol, depth
        ts = self.frozen_at or self.clock()
        return OrderBook(
            "paper", SYMBOL, ((self.bid, self.depth),), ((self.ask, self.depth),), ts, ts
        )

    def market_rules(self, symbol: str) -> MarketRules:
        if symbol != SYMBOL:
            raise KeyError(symbol)
        return RULES

    def quote(self) -> PriceQuote:
        ts = self.frozen_at or self.clock()
        return PriceQuote("paper", SYMBOL, self.bid, self.ask, (self.bid + self.ask) / 2, ts, ts)


class FlakyVenue(PaperVenue):
    """Paper venue yang bisa gagal saat memasang stop (S8) atau 'crash' setelah kirim (S6)."""

    stop_failures = 0
    crash_after_send = False
    lookup_fails = False

    def place(self, order: OrderRequest):  # type: ignore[no-untyped-def]
        if order.type == "stop_market" and self.stop_failures > 0:
            self.stop_failures -= 1
            raise VenueError("injected stop placement failure", transient=True)
        ack = super().place(order)
        if self.crash_after_send:
            self.crash_after_send = False
            raise VenueError("connection lost after send", transient=True)
        return ack

    def get_order(self, client_order_id: str):  # type: ignore[no-untyped-def]
        if self.lookup_fails:
            raise VenueError("lookup failed", transient=True)
        return super().get_order(client_order_id)


@dataclass
class Stack:
    conn: sqlite3.Connection
    clock: Clock
    book: Book
    market: StaticMarket
    guardian_feed: StaticFeed
    venue: FlakyVenue
    journal: OmsJournal
    killswitch: KillSwitchStore
    oms: Oms
    guardian: StopGuardian
    config: TaosConfig
    extra: dict[str, Any] = field(default_factory=dict[str, Any])

    def set_price(self, bid: str, ask: str, *, refresh_guardian: bool = True) -> None:
        self.book.bid, self.book.ask = D(bid), D(ask)
        self.refresh(refresh_guardian=refresh_guardian)

    def refresh(self, *, refresh_guardian: bool = True) -> None:
        quote = self.book.quote()
        self.market.quotes[SYMBOL] = quote
        self.market.books[SYMBOL] = self.book.order_book(SYMBOL)
        if refresh_guardian:
            self.guardian_feed.set(quote)

    def tick(self, seconds: float = 1) -> None:
        """Waktu berjalan: venue memproses stop, OMS sinkron, guardian memeriksa."""
        self.clock.advance(seconds)
        if self.book.frozen_at is None:
            self.refresh()
        self.venue.process_market()
        self.oms.sync()
        self.guardian.tick()

    def buy(self, qty: str = "0.1", stop: str = "97.00", **overrides: Any) -> Any:
        intent = OrderIntent(
            venue="paper",
            symbol=SYMBOL,
            side="buy",
            type="market",
            qty=D(qty),
            attached_stop_loss=D(stop) if stop else None,
            created_at=self.clock(),
            **overrides,
        )
        return self.oms.submit(intent)


class PerpFlakyVenue(PaperPerpVenue):
    """Paper perps untuk test stack (F6); kegagalan injeksi tidak dibutuhkan di sini."""

    stop_failures = 0
    crash_after_send = False
    lookup_fails = False


def make_stack(  # noqa: PLR0913 - keyword-only, varian stack test
    tmp_path: Path,
    *,
    native_stop: bool = True,
    reuse: Stack | None = None,
    perp: bool = False,
    venue_cls: type[FlakyVenue] = FlakyVenue,
    venue_kind: VenueKind = "paper",
    **risk: Any,
) -> Stack:
    """Rakit stack baru. `reuse`: simulasi restart di atas DB yang sama (proses lama 'mati')."""
    if reuse is not None:
        reuse.conn.close()
    clock = reuse.clock if reuse is not None else Clock()
    venues = {"paper": {"type": "paper", "market": "perp" if perp else "spot"}}
    config = TaosConfig.model_validate(
        {"equity_allocation": "1000", "venues": venues,
         "risk": {"allowlist": {"paper": [SYMBOL]}, **risk}}
    )  # fmt: skip
    # Guardian berjalan di thread lain; akses diserialkan oleh lock profil OMS.
    conn = db.open_database(tmp_path / "trades.db", "trades", check_same_thread=False)
    book = reuse.book if reuse is not None else Book(clock)
    venue: FlakyVenue = (
        PerpFlakyVenue("paper", book, conn, native_stop=native_stop, clock=clock)  # type: ignore[assignment]
        if perp
        else venue_cls(
            "paper", book, conn, capabilities=VenueCapabilities(native_stop=native_stop),
            clock=clock,
        )
    )  # fmt: skip
    venue.seed_balance("USDT", D(1000))
    market = StaticMarket(atr={SYMBOL: D(2)})
    guardian_feed = StaticFeed({}, clock=clock)
    journal = OmsJournal(conn, clock=clock)
    killswitch = KillSwitchStore(conn, clock=clock)
    builder = SnapshotBuilder(
        config=config,
        venue=venue,
        venue_kind=venue_kind,
        journal=journal,
        market=market,
        killswitch=killswitch,
        fee_rate=D("0.001"),
        clock=clock,
    )
    engine = RiskEngine(RiskLimits.from_config(config), config_hash=config_hash(config))
    oms = Oms(
        profile="demo",
        venue=venue,
        engine=engine,
        journal=journal,
        builder=builder,
        killswitch=killswitch,
        clock=clock,
    )
    guardian = StopGuardian(oms, guardian_feed, stop_attach_timeout_s=10, clock=clock)
    stack = Stack(
        conn, clock, book, market, guardian_feed, venue, journal, killswitch, oms, guardian, config
    )
    stack.refresh()
    if reuse is None:
        assert reconcile(oms) == "ok"
    return stack
