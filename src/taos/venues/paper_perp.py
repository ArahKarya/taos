"""Paper perps venue (F6-2, B33/B35/B36): margin isolated, long/short, funding, likuidasi.

Collateral dalam quote (USDC). Margin posisi = notional masuk / leverage, disimpan sebagai saldo
quote yang terkunci; order pembuka limit/stop mengunci margin + fee sampai terisi. Order
`reduce_only` tidak mengunci apa pun dan ditolak bila melebihi posisi. Funding (per jam) dan
likuidasi bukan fill order TAOS: dilaporkan sebagai `PerpEvent` yang ditarik OMS saat sync.
"""

import logging
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from taos.domain.types import MarketRules, OrderBook
from taos.journal.decimal_codec import from_db, to_db
from taos.oms.perp_positions import liquidation_price
from taos.venues.base import OrderRequest, PerpEvent, VenueCapabilities, VenuePosition
from taos.venues.paper import BookSource, PaperVenue, _Order, _sweep  # pyright: ignore[reportPrivateUsage]

_log = logging.getLogger("taos.venues")
_ZERO = Decimal(0)
_ONE = Decimal(1)
_LOCK_BUFFER = Decimal("1.02")  # cadangan slippage untuk stop/limit pembuka


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PaperPerpVenue(PaperVenue):
    def __init__(  # noqa: PLR0913 - semua keyword-only selain identitas, sumber, dan koneksi
        self,
        name: str,
        source: BookSource,
        connection: sqlite3.Connection,
        *,
        native_stop: bool = True,
        fee_bps: Decimal = Decimal("4.5"),
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        capabilities = VenueCapabilities(
            native_stop=native_stop, reduce_only_native=True, perp=True
        )
        super().__init__(name, source, connection, capabilities=capabilities, fee_bps=fee_bps,
                         clock=clock)  # fmt: skip

    # --- kontrak PerpVenue -----------------------------------------------------------------

    def perp_positions(self) -> Mapping[str, VenuePosition]:
        rows = self._conn.execute(
            "SELECT symbol, qty, avg_entry, margin, leverage FROM paper_perp_positions"
            " WHERE venue = ? ORDER BY symbol",
            (self.name,),
        ).fetchall()
        return {
            str(r[0]): VenuePosition(
                str(r[0]), from_db(r[1]), from_db(r[2]), from_db(r[3]), from_db(r[4])
            )
            for r in rows
        }

    def fetch_perp_events(self, since: datetime) -> tuple[PerpEvent, ...]:
        rows = self._conn.execute(
            "SELECT id, symbol, kind, qty, price, amount, period, at FROM paper_perp_events"
            " WHERE venue = ? AND at >= ? ORDER BY at, rowid",
            (self.name, since.isoformat()),
        ).fetchall()
        return tuple(
            PerpEvent(
                str(r[0]),
                self.name,
                str(r[1]),
                r[2],
                from_db(r[3]),
                from_db(r[4]),
                from_db(r[5]),
                str(r[6]),
                datetime.fromisoformat(str(r[7])),
            )
            for r in rows
        )

    def process_market(self) -> None:
        # Likuidasi dulu: stop yang terisi di harga gap tidak boleh mendahului likuidasi.
        self._mark_to_market()
        super().process_market()

    def _mark_to_market(self) -> None:
        """Likuidasi dan funding per posisi.

        Simplifikasi (review #110, M5): harga likuidasi dihitung dari entry dan leverage, tidak
        dari margin yang berkurang karena funding; selisihnya kecil untuk leverage <= 3x.
        """
        for symbol in tuple(self.perp_positions()):
            try:
                book = self._source.order_book(symbol)
            except Exception:
                _log.warning("no order book for %s; funding/liquidation check waits", symbol)
                continue
            with self._tx():
                self._liquidate_if_needed(symbol, book)
                self._charge_funding(symbol, book)

    # --- penerimaan order ------------------------------------------------------------------

    def _accept(self, order: OrderRequest) -> _Order:
        rules = self.market_rules(order.symbol)
        book = self._source.order_book(order.symbol)
        position = self.perp_positions().get(order.symbol)
        problem = self._perp_problem(order, rules, position)
        if problem is not None:
            return self._store_rejected_order(order, problem)
        if order.type == "market":
            return self._open_market(order, rules, book, reducing=order.reduce_only)
        lock = _ZERO if order.reduce_only else self._opening_lock(order)
        if self._free(rules.quote) < lock:
            return self._store_rejected_order(order, f"insufficient {rules.quote} margin")
        self._reserve(rules.quote, lock)
        placed = self._insert(order, "SUBMITTED", rules.quote, lock)
        return self._advance(placed, book)

    def _perp_problem(
        self, order: OrderRequest, rules: MarketRules, position: VenuePosition | None
    ) -> str | None:
        qty = position.qty if position is not None else _ZERO
        reduces = (qty > 0 and order.side == "sell") or (qty < 0 and order.side == "buy")
        if order.reduce_only:
            ok = reduces and order.qty <= abs(qty)
            return None if ok else "reduce_only order does not reduce the open position"
        if qty != 0 and reduces:
            return "an order against the open position must be reduce_only (no flips)"
        return _leverage_problem(order.leverage or _ONE, rules, position if qty != 0 else None)

    def _opening_lock(self, order: OrderRequest) -> Decimal:
        price = order.limit_price or order.trigger_price or _ZERO
        notional = order.qty * price * _LOCK_BUFFER
        return notional / (order.leverage or _ONE) + notional * self._fee_rate

    def _open_market(
        self, order: OrderRequest, rules: MarketRules, book: OrderBook, *, reducing: bool
    ) -> _Order:
        plan = _sweep(book, order.side, order.qty, None, rules.lot_size)
        notional = sum((p * q for p, q in plan), _ZERO)
        # Penutupan tidak boleh gagal karena saldo bebas: fee dibayar dari margin yang dilepas
        # (review #110, H1 — panic/kill harus selalu bisa meratakan posisi).
        needed = notional / (order.leverage or _ONE) + notional * self._fee_rate
        if not reducing and self._free(rules.quote) < needed:
            return self._store_rejected_order(order, f"insufficient {rules.quote} margin")
        placed = self._insert(order, "SUBMITTED", rules.quote, _ZERO)
        placed = self._fill_plan(placed, plan, rules, from_locked=False)
        status = "FILLED" if placed.remaining == 0 else "EXPIRED"
        return self._update(placed, status=status)

    # --- penyelesaian fill -----------------------------------------------------------------

    def _apply_fill(
        self, order: _Order, price: Decimal, qty: Decimal, rules: MarketRules, *, from_locked: bool
    ) -> _Order:
        request = order.request
        notional = price * qty
        fee = notional * self._fee_rate
        position = self.perp_positions().get(request.symbol)
        current = position.qty if position is not None else _ZERO
        delta = qty if request.side == "buy" else -qty
        locked = order.locked_amount
        if current == 0 or (current > 0) == (delta > 0):
            leverage = request.leverage or (position.leverage if position else _ONE)
            margin_add = notional / leverage
            locked = self._fund(margin_add, fee, locked, from_locked, rules.quote)
            self._grow(
                request.symbol,
                position=position,
                delta=delta,
                price=price,
                margin_add=margin_add,
                leverage=leverage,
            )
        else:
            self._shrink(
                request.symbol,
                position=position,
                delta=delta,
                price=price,
                fee=fee,
                quote=rules.quote,
            )
        self._insert_fill(order, price, qty, fee, rules.quote)
        return self._update(order, filled_qty=order.filled_qty + qty, locked_amount=locked)

    def _fund(
        self, margin_add: Decimal, fee: Decimal, locked: Decimal, from_locked: bool, quote: str
    ) -> Decimal:
        """Margin tetap terkunci (pindah dari kunci order bila ada); fee dibayar."""
        if from_locked:
            from_order = min(margin_add, locked)
            locked -= from_order
            self._adjust(quote, free=-(margin_add - from_order), locked=margin_add - from_order)
            fee_locked = min(fee, locked)
            locked -= fee_locked
            self._adjust(quote, locked=-fee_locked, free=-(fee - fee_locked))
            return locked
        self._adjust(quote, free=-(margin_add + fee), locked=margin_add)
        return locked

    def _grow(  # noqa: PLR0913 - status posisi venue yang diperbarui
        self,
        symbol: str,
        *,
        position: VenuePosition | None,
        delta: Decimal,
        price: Decimal,
        margin_add: Decimal,
        leverage: Decimal,
    ) -> None:
        old_qty = position.qty if position is not None else _ZERO
        old_avg = position.avg_entry if position is not None else _ZERO
        old_margin = position.margin if position is not None else _ZERO
        new_qty = old_qty + delta
        average = (abs(old_qty) * old_avg + abs(delta) * price) / abs(new_qty)
        self._save(symbol, new_qty, average, old_margin + margin_add, leverage)

    def _shrink(  # noqa: PLR0913 - status posisi venue yang diperbarui
        self,
        symbol: str,
        *,
        position: VenuePosition | None,
        delta: Decimal,
        price: Decimal,
        fee: Decimal,
        quote: str,
    ) -> None:
        assert position is not None  # noqa: S101 - _perp_problem menjamin ada posisi yang dikurangi
        closed = min(abs(delta), abs(position.qty))
        sign = _ONE if position.qty > 0 else -_ONE
        pnl = (price - position.avg_entry) * closed * sign
        release = position.margin * closed / abs(position.qty)
        credit = release + pnl - fee
        if credit < 0:
            # Isolated (review #110, M2): rugi bagian ini paling banyak margin yang dilepas,
            # walau stop terisi jauh melewati harga likuidasi (gap).
            _log.error("paper perp loss on %s exceeds its margin; capped (isolated)", symbol)
            credit = _ZERO
        self._adjust(quote, locked=-release, free=credit)
        remaining = position.qty - closed * sign
        if remaining == 0:
            self._delete(symbol)
        else:
            self._save(symbol, remaining, position.avg_entry, position.margin - release,
                       position.leverage)  # fmt: skip

    # --- funding dan likuidasi -------------------------------------------------------------

    def _liquidate_if_needed(self, symbol: str, book: OrderBook) -> None:
        position = self.perp_positions().get(symbol)
        mark = _mid(book)
        if position is None or position.qty == 0 or mark is None:
            return
        rules = self.market_rules(symbol)
        long = position.qty > 0
        liq = liquidation_price(position.avg_entry, position.leverage, long,
                                rules.maintenance_margin)  # fmt: skip
        if (long and mark > liq) or (not long and mark < liq):
            return
        pnl = (liq - position.avg_entry) * position.qty
        returned = max(position.margin + pnl, _ZERO)
        self._adjust(rules.quote, locked=-position.margin, free=returned)
        self._delete(symbol)
        self._cancel_reducing(symbol)
        now = self._clock()
        self._event(
            symbol,
            kind="liquidation",
            qty=position.qty,
            price=liq,
            amount=returned,
            period=now.isoformat(),
            at=now,
        )
        _log.error("paper perp %s liquidated at %s (mark %s)", symbol, liq, mark)

    def _charge_funding(self, symbol: str, book: OrderBook) -> None:
        position = self.perp_positions().get(symbol)
        mark = _mid(book)
        if position is None or position.qty == 0 or mark is None:
            return
        now = self._clock()
        period = now.strftime("%Y-%m-%dT%H")
        if self._has_event(symbol, "funding", period):
            return
        rate = self._funding_rate(symbol)
        amount = -position.qty * mark * rate
        quote = self.market_rules(symbol).quote
        free = self._free(quote)
        if amount < 0 and free + amount < 0:
            # Saldo bebas habis: sisanya diambil dari margin posisi (isolated).
            from_margin = min(-(free + amount), position.margin)
            self._adjust(quote, free=-free, locked=-from_margin)
            self._save(symbol, position.qty, position.avg_entry, position.margin - from_margin,
                       position.leverage)  # fmt: skip
        else:
            self._adjust(quote, free=amount)
        self._event(
            symbol,
            kind="funding",
            qty=position.qty,
            price=mark,
            amount=amount,
            period=period,
            at=now,
        )

    def _funding_rate(self, symbol: str) -> Decimal:
        source = self._source
        if isinstance(source, FundingRateProvider):
            try:
                return source.funding_rate(symbol)
            except Exception:
                _log.warning("funding rate for %s unavailable; charged 0", symbol)
        return _ZERO

    def _cancel_reducing(self, symbol: str) -> None:
        for order in self._load_orders(open_only=True):
            if order.request.symbol == symbol and order.request.reduce_only:
                self._release(order.locked_asset, order.locked_amount)
                self._update(order, status="CANCELLED", locked_amount=_ZERO)

    # --- penyimpanan -----------------------------------------------------------------------

    def _save(
        self, symbol: str, qty: Decimal, avg: Decimal, margin: Decimal, leverage: Decimal
    ) -> None:
        self._conn.execute(
            "INSERT INTO paper_perp_positions (venue, symbol, qty, avg_entry, margin, leverage)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (venue, symbol) DO UPDATE SET"
            " qty = excluded.qty, avg_entry = excluded.avg_entry, margin = excluded.margin,"
            " leverage = excluded.leverage",
            (self.name, symbol, to_db(qty), to_db(avg), to_db(margin), to_db(leverage)),
        )

    def _delete(self, symbol: str) -> None:
        self._conn.execute(
            "DELETE FROM paper_perp_positions WHERE venue = ? AND symbol = ?", (self.name, symbol)
        )

    def _has_event(self, symbol: str, kind: str, period: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM paper_perp_events"
            " WHERE venue = ? AND symbol = ? AND kind = ? AND period = ?",
            (self.name, symbol, kind, period),
        ).fetchone()
        return row is not None

    def _event(  # noqa: PLR0913 - mencerminkan kolom paper_perp_events
        self,
        symbol: str,
        *,
        kind: str,
        qty: Decimal,
        price: Decimal,
        amount: Decimal,
        period: str,
        at: datetime,
    ) -> None:
        self._conn.execute(
            "INSERT INTO paper_perp_events"
            " (id, venue, symbol, kind, qty, price, amount, period, at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, self.name, symbol, kind, to_db(qty), to_db(price), to_db(amount),
             period, at.isoformat()),
        )  # fmt: skip


@runtime_checkable
class FundingRateProvider(Protocol):
    def funding_rate(self, symbol: str) -> Decimal: ...


def _leverage_problem(
    leverage: Decimal, rules: MarketRules, position: VenuePosition | None
) -> str | None:
    if leverage <= 0 or (rules.max_leverage is not None and leverage > rules.max_leverage):
        return f"leverage {leverage} outside the venue limit {rules.max_leverage}"
    if _ONE / leverage <= rules.maintenance_margin:
        return f"leverage {leverage} would be liquidated immediately"
    if position is not None and leverage != position.leverage:
        return f"leverage {leverage} differs from the open position ({position.leverage})"
    return None


def _mid(book: OrderBook) -> Decimal | None:
    if book.best_bid is None or book.best_ask is None:
        return None
    return (book.best_bid + book.best_ask) / 2
