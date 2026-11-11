"""Paper venue (FR-VEN-02): bursa tiruan yang mengisi order dari order book live.

- Market order menyapu level book (slippage berbasis kedalaman); sisa yang tidak tertampung
  kedalaman book berakhir `EXPIRED`.
- Limit yang bisa langsung dieksekusi terisi sampai harga limit; sisanya menunggu `process_market`.
- Stop/take-profit hanya diterima jika `native_stop` aktif, sehingga paper venue bisa meniru venue
  tanpa stop native (stop guardian yang menjaga).
- Fee `fee_bps` dari nilai fill; untuk beli dipotong dari base asset (meniru Binance spot).
- Saldo, order, dan fill disimpan di `trades.db`, jadi bertahan setelah restart.
"""

import logging
import sqlite3
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol, cast

from taos.domain.rounding import floor_to_step, validate_order
from taos.domain.types import (
    Balance,
    Fill,
    MarketRules,
    OrderBook,
    OrderIntent,
    OrderStatus,
    OrderType,
    Side,
    VenueAck,
    VenueOrder,
)
from taos.journal.decimal_codec import from_db, from_db_optional, to_db, to_db_optional
from taos.venues.base import OrderRequest, VenueCapabilities, VenueError

_ZERO = Decimal(0)
_log = logging.getLogger("taos.venues")
_STOPS: frozenset[str] = frozenset({"stop_market", "stop_limit", "take_profit_market"})
_OPEN = ("SUBMITTED", "PARTIALLY_FILLED")
# Beli stop di spot tidak tahu harga eksekusinya; kunci dana dengan cadangan 10% di atas trigger.
_BUY_STOP_BUFFER = Decimal("1.1")
_BPS = Decimal(10_000)


class BookSource(Protocol):
    """Yang dibutuhkan paper venue dari market data (bagian dari MarketDataSource)."""

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook: ...

    def market_rules(self, symbol: str) -> MarketRules: ...


@dataclass(frozen=True)
class _Order:
    request: OrderRequest
    venue_order_id: str
    filled_qty: Decimal
    status: OrderStatus
    triggered: bool
    locked_asset: str
    locked_amount: Decimal
    reason: str = ""

    @property
    def remaining(self) -> Decimal:
        return self.request.qty - self.filled_qty


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PaperVenue:
    def __init__(  # noqa: PLR0913 - semua keyword-only selain identitas, sumber, dan koneksi
        self,
        name: str,
        source: BookSource,
        connection: sqlite3.Connection,
        *,
        capabilities: VenueCapabilities,
        fee_bps: Decimal = Decimal(10),
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.name = name
        self._source = source
        self._conn = connection
        self._capabilities = capabilities
        self._fee_rate = fee_bps / _BPS
        self._clock = clock
        self._rules: dict[str, MarketRules] = {}
        self._failures: dict[str, int] = {}

    # --- kontrak Venue ---------------------------------------------------------------------

    def capabilities(self) -> VenueCapabilities:
        return self._capabilities

    def market_rules(self, symbol: str) -> MarketRules:
        if symbol not in self._rules:
            self._rules[symbol] = self._source.market_rules(symbol)
        return self._rules[symbol]

    def balances(self) -> Mapping[str, Balance]:
        rows = self._conn.execute(
            "SELECT asset, free, locked FROM paper_balances WHERE venue = ? ORDER BY asset",
            (self.name,),
        ).fetchall()
        return {r[0]: Balance(r[0], from_db(r[1]), from_db(r[2])) for r in rows}

    def open_orders(self) -> tuple[VenueOrder, ...]:
        return tuple(_public(o) for o in self._load_orders(open_only=True))

    def get_order(self, client_order_id: str) -> VenueOrder | None:
        order = self._load(client_order_id)
        return _public(order) if order else None

    def place(self, order: OrderRequest) -> VenueAck:
        try:
            return self._place(order)
        except VenueError:
            raise
        except Exception as exc:
            # Data pasar (book/aturan) tidak tersedia: bagi OMS ini kegagalan venue sementara.
            raise VenueError(
                f"market data unavailable: {type(exc).__name__}", transient=True
            ) from None

    def _place(self, order: OrderRequest) -> VenueAck:
        self._maybe_fail("place")
        existing = self._load(order.client_order_id)
        if existing is not None:
            # Idempoten: client_order_id yang sama tidak pernah dieksekusi dua kali (FR-OMS-02).
            return _ack(existing)
        problem = self._reject_reason(order)
        with self._tx():
            if problem is not None:
                return self._store_rejected(order, problem)
            placed = self._accept(order)
        return _ack(placed)

    def cancel(self, client_order_id: str) -> VenueAck:
        self._maybe_fail("cancel")
        order = self._load(client_order_id)
        if order is None:
            return VenueAck(client_order_id, False, "VENUE_REJECTED", reason="unknown order")
        if order.status not in _OPEN:
            return VenueAck(client_order_id, False, order.status, order.venue_order_id,
                            reason=f"order is {order.status}")  # fmt: skip
        with self._tx():
            self._release(order.locked_asset, order.locked_amount)
            self._update(order, status="CANCELLED", locked_amount=_ZERO)
        return VenueAck(client_order_id, True, "CANCELLED", order.venue_order_id)

    def fetch_fills(self, since: datetime) -> tuple[Fill, ...]:
        self._maybe_fail("fetch_fills")
        rows = self._conn.execute(
            "SELECT venue_fill_id, client_order_id, symbol, side, qty, price, fee, fee_asset, at"
            " FROM paper_fills WHERE venue = ? AND at > ? ORDER BY seq",
            (self.name, since.isoformat()),
        ).fetchall()
        return tuple(
            Fill(self.name, r[0], r[1], r[2], cast("Side", r[3]), from_db(r[4]), from_db(r[5]),
                 from_db(r[6]), r[7], datetime.fromisoformat(r[8]))
            for r in rows
        )  # fmt: skip

    def is_tradable(self, symbol: str) -> bool:
        try:
            book = self._source.order_book(symbol)
        except Exception:
            return False
        return book.best_bid is not None and book.best_ask is not None

    # --- khusus paper ----------------------------------------------------------------------

    def seed_balance(self, asset: str, amount: Decimal) -> None:
        """Saldo awal; hanya berlaku jika aset itu belum pernah ada (aman dipanggil tiap start)."""
        with self._tx():
            self._conn.execute(
                "INSERT OR IGNORE INTO paper_balances (venue, asset, free, locked)"
                " VALUES (?, ?, ?, '0')",
                (self.name, asset, to_db(amount)),
            )

    def fail_next(self, operation: str, times: int = 1, *, transient: bool = True) -> None:
        """Injeksi kegagalan untuk test (mis. S8: pemasangan stop gagal)."""
        self._failures[operation] = times if transient else -times

    def process_market(self) -> None:
        """Periksa order terbuka terhadap book terkini: trigger stop dan isi limit."""
        for order in self._load_orders(open_only=True):
            try:
                book = self._source.order_book(order.request.symbol)
            except Exception:  # data pasar putus: order tetap menunggu, dicoba tick berikut
                _log.warning(
                    "no order book for %s; order %s waits",
                    order.request.symbol,
                    order.request.client_order_id,
                )
                continue
            with self._tx():
                current = self._load(order.request.client_order_id)
                if current is not None and current.status in _OPEN:
                    self._advance(current, book)

    # --- penerimaan order ------------------------------------------------------------------

    def _reject_reason(self, order: OrderRequest) -> str | None:
        if order.type in _STOPS and not self._capabilities.native_stop:
            return "stop orders are not supported by this venue (no native stop)"
        try:
            rules = self.market_rules(order.symbol)
        except (KeyError, LookupError):
            return f"unknown symbol {order.symbol}"
        book = self._source.order_book(order.symbol)
        reference = (book.best_ask if order.side == "buy" else book.best_bid) or Decimal(1)
        problems = validate_order(_as_intent(self.name, order), rules, reference_price=reference)
        return "; ".join(problems) if problems else None

    def _accept(self, order: OrderRequest) -> _Order:
        rules = self.market_rules(order.symbol)
        book = self._source.order_book(order.symbol)
        if order.type == "market":
            return self._execute_market(order, rules, book)
        asset, amount = _lock_for(order, rules)
        if self._free(asset) < amount:
            return self._store_rejected_order(order, f"insufficient {asset}")
        self._reserve(asset, amount)
        placed = self._insert(order, "SUBMITTED", asset, amount)
        return self._advance(placed, book)

    def _execute_market(self, order: OrderRequest, rules: MarketRules, book: OrderBook) -> _Order:
        plan = _sweep(book, order.side, order.qty, None, rules.lot_size)
        asset = rules.quote if order.side == "buy" else rules.base
        needed = sum((p * q for p, q in plan), _ZERO) if order.side == "buy" else order.qty
        if self._free(asset) < needed:
            return self._store_rejected_order(order, f"insufficient {asset}")
        placed = self._insert(order, "SUBMITTED", asset, _ZERO)
        placed = self._fill_plan(placed, plan, rules, from_locked=False)
        status: OrderStatus = "FILLED" if placed.remaining == 0 else "EXPIRED"
        return self._update(placed, status=status)

    # --- eksekusi --------------------------------------------------------------------------

    def _advance(self, order: _Order, book: OrderBook) -> _Order:
        request = order.request
        if request.type in _STOPS and not order.triggered:
            if not _triggered(request, book):
                return order
            order = self._update(order, triggered=True)
        limit = request.limit_price if request.type in {"limit", "stop_limit"} else None
        rules = self.market_rules(request.symbol)
        plan = _sweep(book, request.side, order.remaining, limit, rules.lot_size)
        if not plan:
            return order
        order = self._fill_plan(order, plan, rules, from_locked=True)
        if order.remaining > 0:
            return self._update(order, status="PARTIALLY_FILLED")
        self._release(order.locked_asset, order.locked_amount)
        return self._update(order, status="FILLED", locked_amount=_ZERO)

    def _fill_plan(
        self,
        order: _Order,
        plan: list[tuple[Decimal, Decimal]],
        rules: MarketRules,
        *,
        from_locked: bool,
    ) -> _Order:
        for price, qty in plan:
            order = self._apply_fill(order, price, qty, rules, from_locked=from_locked)
        return order

    def _apply_fill(
        self, order: _Order, price: Decimal, qty: Decimal, rules: MarketRules, *, from_locked: bool
    ) -> _Order:
        request = order.request
        notional = price * qty
        if request.side == "buy":
            fee, fee_asset = qty * self._fee_rate, rules.base
            spent_asset, spent, received_asset, received = (
                rules.quote,
                notional,
                rules.base,
                qty - fee,
            )
        else:
            fee, fee_asset = notional * self._fee_rate, rules.quote
            spent_asset, spent, received_asset, received = (
                rules.base,
                qty,
                rules.quote,
                notional - fee,
            )
        locked = order.locked_amount
        if from_locked:
            taken = min(spent, locked)
            self._adjust(spent_asset, locked=-taken, free=-(spent - taken))
            locked -= taken
        else:
            self._adjust(spent_asset, free=-spent)
        self._adjust(received_asset, free=received)
        self._insert_fill(order, price, qty, fee, fee_asset)
        return self._update(order, filled_qty=order.filled_qty + qty, locked_amount=locked)

    # --- penyimpanan -----------------------------------------------------------------------

    @contextmanager
    def _tx(self) -> Generator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def _free(self, asset: str) -> Decimal:
        row = self._conn.execute(
            "SELECT free FROM paper_balances WHERE venue = ? AND asset = ?", (self.name, asset)
        ).fetchone()
        return from_db(row[0]) if row else _ZERO

    def _adjust(self, asset: str, *, free: Decimal = _ZERO, locked: Decimal = _ZERO) -> None:
        row = self._conn.execute(
            "SELECT free, locked FROM paper_balances WHERE venue = ? AND asset = ?",
            (self.name, asset),
        ).fetchone()
        current_free, current_locked = (from_db(row[0]), from_db(row[1])) if row else (_ZERO, _ZERO)
        new_free, new_locked = current_free + free, current_locked + locked
        if new_free < 0 or new_locked < 0:
            raise VenueError(f"paper balance for {asset} would go negative", transient=False)
        self._conn.execute(
            "INSERT INTO paper_balances (venue, asset, free, locked) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (venue, asset) DO UPDATE SET free = excluded.free,"
            " locked = excluded.locked",
            (self.name, asset, to_db(new_free), to_db(new_locked)),
        )

    def _reserve(self, asset: str, amount: Decimal) -> None:
        self._adjust(asset, free=-amount, locked=amount)

    def _release(self, asset: str, amount: Decimal) -> None:
        if amount > 0:
            self._adjust(asset, free=amount, locked=-amount)

    def _insert(
        self,
        order: OrderRequest,
        status: OrderStatus,
        asset: str,
        locked: Decimal,
        reason: str = "",
    ) -> _Order:
        now = self._clock().isoformat()
        venue_order_id = f"paper-{order.client_order_id}"
        self._conn.execute(
            "INSERT INTO paper_orders (venue, client_order_id, venue_order_id, symbol, side, type,"
            " qty, filled_qty, limit_price, trigger_price, reduce_only, triggered, locked_asset,"
            " locked_amount, status, reason, created_at, updated_at, leverage)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, '0', ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
            (self.name, order.client_order_id, venue_order_id, order.symbol, order.side,
             order.type, to_db(order.qty), to_db_optional(order.limit_price),
             to_db_optional(order.trigger_price), int(order.reduce_only), asset, to_db(locked),
             status, reason, now, now, to_db_optional(order.leverage)),
        )  # fmt: skip
        return _Order(order, venue_order_id, _ZERO, status, False, asset, locked, reason)

    def _store_rejected(self, order: OrderRequest, reason: str) -> VenueAck:
        return _ack(self._store_rejected_order(order, reason))

    def _store_rejected_order(self, order: OrderRequest, reason: str) -> _Order:
        return self._insert(order, "VENUE_REJECTED", "", _ZERO, reason)

    def _update(
        self,
        order: _Order,
        *,
        status: OrderStatus | None = None,
        filled_qty: Decimal | None = None,
        locked_amount: Decimal | None = None,
        triggered: bool | None = None,
    ) -> _Order:
        updated = _Order(
            request=order.request,
            venue_order_id=order.venue_order_id,
            filled_qty=order.filled_qty if filled_qty is None else filled_qty,
            status=order.status if status is None else status,
            triggered=order.triggered if triggered is None else triggered,
            locked_asset=order.locked_asset,
            locked_amount=order.locked_amount if locked_amount is None else locked_amount,
            reason=order.reason,
        )
        self._conn.execute(
            "UPDATE paper_orders SET filled_qty = ?, status = ?, triggered = ?, locked_amount = ?,"
            " updated_at = ? WHERE venue = ? AND client_order_id = ?",
            (to_db(updated.filled_qty), updated.status, int(updated.triggered),
             to_db(updated.locked_amount), self._clock().isoformat(), self.name,
             order.request.client_order_id),
        )  # fmt: skip
        return updated

    def _insert_fill(
        self, order: _Order, price: Decimal, qty: Decimal, fee: Decimal, fee_asset: str
    ) -> None:
        (seq,) = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM paper_fills WHERE venue = ?", (self.name,)
        ).fetchone()
        request = order.request
        self._conn.execute(
            "INSERT INTO paper_fills (venue, venue_fill_id, client_order_id, symbol, side, qty,"
            " price, fee, fee_asset, at, seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.name, f"{request.client_order_id}-{seq}", request.client_order_id,
             request.symbol, request.side, to_db(qty), to_db(price), to_db(fee), fee_asset,
             self._clock().isoformat(), seq),
        )  # fmt: skip

    def _load(self, client_order_id: str) -> _Order | None:
        orders = self._load_orders(client_order_id=client_order_id)
        return orders[0] if orders else None

    def _load_orders(
        self, *, open_only: bool = False, client_order_id: str | None = None
    ) -> list[_Order]:
        sql = (
            "SELECT client_order_id, venue_order_id, symbol, side, type, qty, filled_qty,"
            " limit_price, trigger_price, reduce_only, triggered, locked_asset, locked_amount,"
            " status, reason, leverage FROM paper_orders WHERE venue = ?"
        )
        params: list[object] = [self.name]
        if open_only:
            sql += " AND status IN ('SUBMITTED', 'PARTIALLY_FILLED')"
        if client_order_id is not None:
            sql += " AND client_order_id = ?"
            params.append(client_order_id)
        rows = self._conn.execute(sql + " ORDER BY created_at, rowid", params).fetchall()
        return [_row_to_order(row) for row in rows]

    def _maybe_fail(self, operation: str) -> None:
        remaining = self._failures.get(operation, 0)
        if remaining == 0:
            return
        transient = remaining > 0
        self._failures[operation] = remaining - 1 if transient else remaining + 1
        raise VenueError(f"injected {operation} failure", transient=transient)


# --- fungsi murni --------------------------------------------------------------------------


def _sweep(
    book: OrderBook, side: Side, qty: Decimal, limit: Decimal | None, lot: Decimal
) -> list[tuple[Decimal, Decimal]]:
    """Rencana fill: ambil level book berurutan sampai qty terpenuhi atau harga melewati limit."""
    levels = book.asks if side == "buy" else book.bids
    plan: list[tuple[Decimal, Decimal]] = []
    remaining = qty
    for price, available in levels:
        if remaining <= 0:
            break
        if limit is not None and (price > limit if side == "buy" else price < limit):
            break
        take = floor_to_step(min(available, remaining), lot)
        if take > 0:
            plan.append((price, take))
            remaining -= take
    return plan


def _triggered(order: OrderRequest, book: OrderBook) -> bool:
    trigger = order.trigger_price
    bid, ask = book.best_bid, book.best_ask
    if trigger is None or bid is None or ask is None:
        return False
    if order.type == "take_profit_market":
        return bid >= trigger if order.side == "sell" else ask <= trigger
    return bid <= trigger if order.side == "sell" else ask >= trigger


def _lock_for(order: OrderRequest, rules: MarketRules) -> tuple[str, Decimal]:
    if order.side == "sell":
        return rules.base, order.qty
    price = order.limit_price or order.trigger_price or _ZERO
    if order.type in {"stop_market", "take_profit_market"}:
        price *= _BUY_STOP_BUFFER
    return rules.quote, order.qty * price


def _as_intent(venue: str, order: OrderRequest) -> OrderIntent:
    return OrderIntent(
        venue=venue,
        symbol=order.symbol,
        side=order.side,
        type=order.type,
        qty=order.qty,
        limit_price=order.limit_price,
        trigger_price=order.trigger_price,
        reduce_only=order.reduce_only,
        origin="operator",
    )


def _row_to_order(row: tuple[object, ...]) -> _Order:
    request = OrderRequest(
        client_order_id=str(row[0]),
        symbol=str(row[2]),
        side=cast("Side", row[3]),
        type=cast("OrderType", row[4]),
        qty=from_db(str(row[5])),
        limit_price=from_db_optional(cast("str | None", row[7])),
        trigger_price=from_db_optional(cast("str | None", row[8])),
        reduce_only=bool(row[9]),
        leverage=from_db_optional(cast("str | None", row[15])),
    )
    return _Order(
        request=request,
        venue_order_id=str(row[1]),
        filled_qty=from_db(str(row[6])),
        status=cast("OrderStatus", row[13]),
        triggered=bool(row[10]),
        locked_asset=str(row[11]),
        locked_amount=from_db(str(row[12])),
        reason=str(row[14]),
    )


def _public(order: _Order) -> VenueOrder:
    request = order.request
    return VenueOrder(
        client_order_id=request.client_order_id,
        venue_order_id=order.venue_order_id,
        symbol=request.symbol,
        side=request.side,
        type=request.type,
        qty=request.qty,
        filled_qty=order.filled_qty,
        status=order.status,
        limit_price=request.limit_price,
        trigger_price=request.trigger_price,
        reduce_only=request.reduce_only,
    )


def _ack(order: _Order) -> VenueAck:
    accepted = order.status != "VENUE_REJECTED"
    return VenueAck(
        order.request.client_order_id,
        accepted,
        order.status,
        order.venue_order_id if accepted else None,
        reason=order.reason,
    )
