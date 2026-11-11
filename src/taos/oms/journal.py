"""`OmsJournal`: penulis tabel OMS di trades.db (intent, keputusan, order, event, fill, posisi).

Setiap perubahan yang menyentuh lebih dari satu baris memakai satu transaksi `BEGIN IMMEDIATE`.
Semua angka finansial lewat `decimal_codec`.
"""

import json
import logging
import sqlite3
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, cast

from taos.domain.types import (
    Fill,
    OrderIntent,
    OrderRole,
    OrderStatus,
    OrderType,
    Position,
    Side,
    StopMode,
)
from taos.journal.decimal_codec import from_db, from_db_optional, to_db, to_db_optional
from taos.oms.state_machine import ACTIVE, check_transition
from taos.risk.engine import RiskDecision

if TYPE_CHECKING:
    from taos.venues.base import PerpEvent

_ZERO = Decimal(0)
_log = logging.getLogger("taos.oms")
WIB = timedelta(hours=7)  # hari trading R15 dimulai 00:00 WIB


@dataclass(frozen=True)
class OrderRecord:
    id: str
    intent_id: str
    client_order_id: str
    role: OrderRole
    status: OrderStatus
    venue: str
    symbol: str
    side: Side
    type: OrderType
    qty: Decimal
    filled_qty: Decimal
    net_qty: Decimal
    avg_price: Decimal | None
    price_ref: Decimal | None
    limit_price: Decimal | None
    trigger_price: Decimal | None
    reduce_only: bool
    origin: str
    strategy_id: str | None
    attached_stop_loss: Decimal | None
    created_at: datetime
    leverage: Decimal | None = None  # perps (F6): leverage intent pembuka

    @property
    def remaining(self) -> Decimal:
        return self.qty - self.filled_qty


def _utcnow() -> datetime:
    return datetime.now(UTC)


def position_id(venue: str, symbol: str) -> str:
    return f"{venue}:{symbol}"


@dataclass(frozen=True)
class SignalRecord:
    strategy_id: str
    symbol: str
    venue: str
    direction: Literal["long", "short", "flat"]
    idempotency_key: str
    rationale: str = ""
    strength: Decimal | None = None
    session_id: str = ""


class OmsJournal:
    def __init__(
        self, connection: sqlite3.Connection, *, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        self.connection = connection
        self._clock = clock

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")

    # --- strategi dan sinyal (FR-JRN-02) ----------------------------------------------------

    def ensure_strategy(self, name: str, version: str, *, created_by: str) -> str:
        """Id baris `strategies` untuk (nama, versi); dibuat jika belum ada."""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM strategies WHERE name = ? AND version = ?", (name, version)
            ).fetchone()
            if row is not None:
                return str(row[0])
            strategy_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO strategies (id, name, version, status, created_by, created_at)"
                " VALUES (?, ?, ?, 'active', ?, ?)",
                (strategy_id, name, version, created_by, self._now()),
            )
            return strategy_id

    def record_signal(self, signal: SignalRecord) -> str | None:
        """Catat sinyal sebelum diproses. None jika idempotency key sudah ada (candle yang sama)."""
        signal_id = uuid.uuid4().hex
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO signals (id, strategy_id, symbol, venue, direction,"
                " strength, rationale, source, session_id, message_id, idempotency_key, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'scan', ?, '', ?, ?)",
                (
                    signal_id,
                    signal.strategy_id,
                    signal.symbol,
                    signal.venue,
                    signal.direction,
                    to_db_optional(signal.strength),
                    signal.rationale,
                    signal.session_id,
                    signal.idempotency_key,
                    self._now(),
                ),
            )
        return signal_id if cursor.rowcount == 1 else None

    # --- intent dan keputusan --------------------------------------------------------------

    def record_intent(self, conn: sqlite3.Connection, intent: OrderIntent) -> None:
        conn.execute(
            "INSERT INTO order_intents (id, signal_id, strategy_id, venue, symbol, side, type, qty,"
            " limit_price, trigger_price, attached_stop_loss, reduce_only, leverage, origin,"
            " rationale, session_id, message_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                intent.intent_id,
                intent.signal_id,
                intent.strategy_id or None,
                intent.venue,
                intent.symbol,
                intent.side,
                intent.type,
                to_db(intent.qty),
                to_db_optional(intent.limit_price),
                to_db_optional(intent.trigger_price),
                to_db_optional(intent.attached_stop_loss),
                int(intent.reduce_only),
                to_db_optional(intent.leverage),
                intent.origin,
                intent.rationale,
                intent.session_id,
                intent.message_id,
                intent.created_at.isoformat(),
            ),
        )

    def record_decision(
        self, conn: sqlite3.Connection, intent_id: str, decision: RiskDecision
    ) -> None:
        conn.execute(
            "INSERT INTO risk_decisions (id, intent_id, decision, failed_check, failure_category,"
            " details_json, config_hash, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uuid.uuid4().hex,
                intent_id,
                "approved" if decision.approved else "rejected",
                decision.failed_check,
                decision.failure_category,
                decision.details_json(),
                decision.config_hash,
                self._now(),
            ),
        )

    # --- order -----------------------------------------------------------------------------

    def insert_order(  # noqa: PLR0913 - mencerminkan kolom orders
        self,
        conn: sqlite3.Connection,
        intent: OrderIntent,
        *,
        client_order_id: str,
        role: OrderRole,
        price_ref: Decimal | None,
        parent_order_id: str | None = None,
    ) -> str:
        order_id = uuid.uuid4().hex
        now = self._now()
        conn.execute(
            "INSERT INTO orders (id, intent_id, parent_order_id, role, client_order_id, status,"
            " qty, filled_qty, net_qty, price_ref, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'PROPOSED', ?, '0', '0', ?, ?, ?)",
            (
                order_id,
                intent.intent_id,
                parent_order_id,
                role,
                client_order_id,
                to_db(intent.qty),
                to_db_optional(price_ref),
                now,
                now,
            ),
        )
        self._event(conn, order_id, None, "PROPOSED", {})
        return order_id

    def transition(
        self,
        conn: sqlite3.Connection,
        order_id: str,
        target: OrderStatus,
        payload: dict[str, object] | None = None,
    ) -> None:
        current = self._status(conn, order_id)
        check_transition(current, target)
        conn.execute(
            "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
            (target, self._now(), order_id),
        )
        self._event(conn, order_id, current, target, payload or {})

    def set_venue_order_id(self, conn: sqlite3.Connection, order_id: str, venue_id: str) -> None:
        conn.execute("UPDATE orders SET venue_order_id = ? WHERE id = ?", (venue_id, order_id))

    def order_by_client_id(self, client_order_id: str) -> OrderRecord | None:
        rows = self._orders("o.client_order_id = ?", (client_order_id,))
        return rows[0] if rows else None

    def order(self, order_id: str) -> OrderRecord | None:
        rows = self._orders("o.id = ?", (order_id,))
        return rows[0] if rows else None

    def active_orders(self, venue: str | None = None) -> list[OrderRecord]:
        if venue is None:
            return self._orders(_ACTIVE_SQL, ())
        return self._orders(_ACTIVE_SQL + " AND i.venue = ?", (venue,))

    def orders_with_status(self, status: OrderStatus) -> list[OrderRecord]:
        return self._orders("o.status = ?", (status,))

    def count_opening_orders_since(self, since: datetime) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) FROM orders o JOIN order_intents i ON i.id = o.intent_id"
            " WHERE o.role = 'entry' AND o.created_at >= ?",
            (since.isoformat(),),
        ).fetchone()
        return int(row[0])

    # --- fill dan posisi -------------------------------------------------------------------

    def record_fill(self, conn: sqlite3.Connection, order_id: str, fill: Fill) -> bool:
        """Simpan fill; False jika sudah pernah dicatat (unik per venue)."""
        cursor = conn.execute(
            "INSERT OR IGNORE INTO fills (id, order_id, venue, venue_fill_id, qty, price, fee,"
            " fee_asset, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uuid.uuid4().hex,
                order_id,
                fill.venue,
                fill.venue_fill_id,
                to_db(fill.qty),
                to_db(fill.price),
                to_db(fill.fee),
                fill.fee_asset,
                fill.at.isoformat(),
            ),
        )
        return cursor.rowcount == 1

    def update_fill_totals(
        self, conn: sqlite3.Connection, order_id: str, *, qty: Decimal, net: Decimal, price: Decimal
    ) -> None:
        order = self._raw_fill_totals(conn, order_id)
        filled, net_total, avg = order
        new_filled = filled + qty
        new_avg = ((avg or _ZERO) * filled + price * qty) / new_filled
        conn.execute(
            "UPDATE orders SET filled_qty = ?, net_qty = ?, avg_price = ?, updated_at = ?"
            " WHERE id = ?",
            (to_db(new_filled), to_db(net_total + net), to_db(new_avg), self._now(), order_id),
        )

    def last_fill_at(self, venue: str) -> datetime | None:
        row = self.connection.execute(
            "SELECT MAX(at) FROM fills WHERE venue = ?", (venue,)
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def record_perp_event(self, conn: sqlite3.Connection, event: "PerpEvent") -> bool:
        """Catat event funding/likuidasi venue (F6); False bila sudah tercatat (idempoten)."""
        cursor = conn.execute(
            "INSERT OR IGNORE INTO perp_events (id, venue, symbol, kind, qty, price, amount,"
            " period, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (event.id, event.venue, event.symbol, event.kind, to_db(event.qty),
             to_db(event.price), to_db(event.amount), event.period, event.at.isoformat()),
        )  # fmt: skip
        return cursor.rowcount == 1

    def last_perp_event_at(self, venue: str) -> datetime | None:
        row = self.connection.execute(
            "SELECT MAX(at) FROM perp_events WHERE venue = ?", (venue,)
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def position(self, venue: str, symbol: str) -> Position | None:
        rows = self._positions("venue = ? AND symbol = ?", (venue, symbol))
        return rows[0] if rows else None

    def positions(self) -> list[Position]:
        return self._positions("CAST(qty AS REAL) != 0", ())

    def save_position(
        self,
        conn: sqlite3.Connection,
        position: Position,
        *,
        dust_qty: Decimal = _ZERO,
        dust_cost: Decimal = _ZERO,
        stop_order_id: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO positions (id, venue, symbol, strategy_id, qty, dust_qty, avg_entry,"
            " stop_price, stop_mode, stop_order_id, realized_pnl, unrealized_pnl, leverage,"
            " liquidation_price, updated_at)"
            " VALUES (?, ?, ?, ?, ?, '0', ?, ?, ?, ?, ?, '0', ?, ?, ?)"
            " ON CONFLICT (id) DO UPDATE SET qty = excluded.qty, avg_entry = excluded.avg_entry,"
            " strategy_id = excluded.strategy_id, leverage = excluded.leverage,"
            " liquidation_price = excluded.liquidation_price,"
            " stop_price = excluded.stop_price, stop_mode = excluded.stop_mode,"
            " stop_order_id = excluded.stop_order_id, realized_pnl = excluded.realized_pnl,"
            " updated_at = excluded.updated_at",
            (
                position_id(position.venue, position.symbol),
                position.venue,
                position.symbol,
                position.strategy_id,
                to_db(position.qty),
                to_db(position.avg_entry),
                to_db_optional(position.stop_price),
                position.stop_mode,
                stop_order_id,
                to_db(position.realized_pnl),
                to_db_optional(position.leverage),
                to_db_optional(position.liquidation_price),
                self._now(),
            ),
        )
        if dust_qty > 0:
            # Dust diakumulasi terpisah sampai entry berikutnya menggabungkannya (#50).
            self._add_dust(conn, position, dust_qty, dust_cost)

    def track_trade(
        self,
        conn: sqlite3.Connection,
        before: Position | None,
        after: Position,
        *,
        order_id: str,
        at: datetime,
    ) -> None:
        """Catat siklus trade (F2-10): buka saat 0 -> long, tutup saat long -> flat.

        Best-effort di dalam SAVEPOINT: ledger evaluasi tidak boleh membatalkan pembukuan fill dan
        posisi (review #51).
        """
        conn.execute("SAVEPOINT track_trade")
        try:
            self._track_trade(conn, before, after, order_id=order_id, at=at.astimezone(UTC))
        except (sqlite3.Error, ArithmeticError, ValueError):
            _log.exception("trade ledger update failed for %s %s", after.venue, after.symbol)
            conn.execute("ROLLBACK TO track_trade")
        conn.execute("RELEASE track_trade")

    def _track_trade(
        self,
        conn: sqlite3.Connection,
        before: Position | None,
        after: Position,
        *,
        order_id: str,
        at: datetime,
    ) -> None:
        held = before is not None and before.qty != 0  # long atau short (F6)
        if not held and after.qty != 0:
            # Baris terbuka yang basi (posisi sudah flat tanpa tercatat) ditutup tanpa PnL.
            conn.execute(
                "UPDATE trades SET closed_at = ?, realized_pnl = '0' WHERE venue = ?"
                " AND symbol = ? AND closed_at IS NULL",
                (at.isoformat(), after.venue, after.symbol),
            )
            conn.execute(
                "INSERT INTO trades (id, venue, symbol, strategy_id, entry_order_id, opened_at,"
                " realized_at_open) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex,
                    after.venue,
                    after.symbol,
                    after.strategy_id,
                    order_id,
                    at.isoformat(),
                    to_db(after.realized_pnl),
                ),
            )
        elif held and after.qty == 0:
            row = conn.execute(
                "SELECT id, realized_at_open FROM trades WHERE venue = ? AND symbol = ?"
                " AND closed_at IS NULL",
                (after.venue, after.symbol),
            ).fetchone()
            if row is None:
                return  # posisi dibuka sebelum ledger trade ada (migrasi 0004)
            pnl = after.realized_pnl - from_db(row[1])
            conn.execute(
                "UPDATE trades SET closed_at = ?, realized_pnl = ? WHERE id = ?",
                (at.isoformat(), to_db(pnl), row[0]),
            )

    def dust_cost(self, venue: str, symbol: str) -> Decimal:
        row = self.connection.execute(
            "SELECT dust_cost FROM positions WHERE venue = ? AND symbol = ?", (venue, symbol)
        ).fetchone()
        return from_db(row[0]) if row else _ZERO

    def dust_qty(self, venue: str, symbol: str) -> Decimal:
        row = self.connection.execute(
            "SELECT dust_qty FROM positions WHERE venue = ? AND symbol = ?", (venue, symbol)
        ).fetchone()
        return from_db(row[0]) if row else _ZERO

    def stop_order_id(self, venue: str, symbol: str) -> str | None:
        row = self.connection.execute(
            "SELECT stop_order_id FROM positions WHERE venue = ? AND symbol = ?", (venue, symbol)
        ).fetchone()
        return str(row[0]) if row and row[0] else None

    def position_opened_at(self, venue: str, symbol: str) -> datetime | None:
        """Waktu fill entry pertama sejak posisi terakhir kali kosong (untuk watchdog stop)."""
        row = self.connection.execute(
            "SELECT MIN(f.at) FROM fills f JOIN orders o ON o.id = f.order_id"
            " JOIN order_intents i ON i.id = o.intent_id"
            " WHERE i.venue = ? AND i.symbol = ? AND o.role = 'entry'"
            " AND f.at >= COALESCE((SELECT MAX(f2.at) FROM fills f2 JOIN orders o2"
            "  ON o2.id = f2.order_id JOIN order_intents i2 ON i2.id = o2.intent_id"
            "  WHERE i2.venue = ? AND i2.symbol = ? AND o2.role != 'entry'), '')",
            (venue, symbol, venue, symbol),
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    # --- guardian, rekonsiliasi, PnL -------------------------------------------------------

    def guardian_event(self, position: Position, event: str, price: Decimal | None = None) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO guardian_events (id, position_id, event, price, at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex,
                    position_id(position.venue, position.symbol),
                    event,
                    to_db_optional(price),
                    self._now(),
                ),
            )

    def record_reconciliation(
        self, venue: str, status: str, diffs: list[dict[str, str]], dust: list[dict[str, str]]
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO reconciliations (id, venue, status, diffs_json, dust_ignored_json, at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, venue, status, json.dumps(diffs), json.dumps(dust), self._now()),
            )

    def reconciliation_ok(self, venue: str, *, max_age: timedelta | None = None) -> bool:
        row = self.connection.execute(
            "SELECT status, at FROM reconciliations WHERE venue = ? ORDER BY at DESC, rowid DESC"
            " LIMIT 1",
            (venue,),
        ).fetchone()
        # Belum pernah direkonsiliasi = tidak sehat (fail-closed sampai rekonsiliasi pertama).
        if not row or row[0] not in {"ok", "dust_only"}:
            return False
        # Hasil lama tidak berlaku selamanya: loop yang mati/macet membuat R5 menolak.
        return max_age is None or self._clock() - datetime.fromisoformat(row[1]) <= max_age

    def latest_reconciliations(self) -> dict[str, dict[str, object]]:
        """Hasil rekonsiliasi terakhir per venue, untuk `taos status`."""
        rows = self.connection.execute(
            "SELECT venue, status, diffs_json, at FROM reconciliations r"
            " WHERE rowid = (SELECT rowid FROM reconciliations r2 WHERE r2.venue = r.venue"
            "  ORDER BY at DESC, rowid DESC LIMIT 1) ORDER BY venue"
        ).fetchall()
        return {
            str(venue): {"status": str(status), "at": str(at), "diffs": json.loads(diffs)}
            for venue, status, diffs, at in rows
        }

    def record_pnl(self, profile: str, equity: Decimal, realized: Decimal) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO pnl_snapshots"
                " (id, profile, equity, realized, unrealized, llm_cost, at)"
                " VALUES (?, ?, ?, ?, '0', '0', ?)",
                (uuid.uuid4().hex, profile, to_db(equity), to_db(realized), self._now()),
            )

    def external_balances(self, venue: str) -> dict[str, Decimal] | None:
        """Baseline saldo milik operator (B22); None bila belum pernah dicatat untuk venue ini."""
        rows = self.connection.execute(
            "SELECT asset, qty FROM external_balances WHERE venue = ?", (venue,)
        ).fetchall()
        marker = self.connection.execute(
            "SELECT 1 FROM external_baselines WHERE venue = ?", (venue,)
        ).fetchone()
        if not rows and marker is None:
            return None
        return {str(asset): from_db(qty) for asset, qty in rows}

    def set_external_balances(
        self, venue: str, balances: dict[str, Decimal], *, note: str = ""
    ) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM external_balances WHERE venue = ?", (venue,))
            for asset, qty in sorted(balances.items()):
                if qty > 0:
                    conn.execute(
                        "INSERT INTO external_balances (venue, asset, qty, recorded_at)"
                        " VALUES (?, ?, ?, ?)",
                        (venue, asset, to_db(qty), self._now()),
                    )
            conn.execute(
                "INSERT INTO external_baselines (venue, recorded_at, note) VALUES (?, ?, ?)"
                " ON CONFLICT (venue) DO UPDATE SET recorded_at = excluded.recorded_at,"
                " note = excluded.note",
                (venue, self._now(), note),
            )

    def has_trading_history(self, venue: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM orders o JOIN order_intents i ON i.id = o.intent_id"
            " WHERE i.venue = ? LIMIT 1",
            (venue,),
        ).fetchone()
        return row is not None

    def realized_total(self, venue: str) -> Decimal:
        """PnL terealisasi seluruh posisi venue ini, termasuk yang sudah flat."""
        rows = self.connection.execute(
            "SELECT realized_pnl FROM positions WHERE venue = ?", (venue,)
        ).fetchall()
        return sum((from_db(r[0]) for r in rows), _ZERO)

    def latest_pnl_at(self) -> datetime | None:
        row = self.connection.execute("SELECT MAX(at) FROM pnl_snapshots").fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def day_start_and_peak(self, now: datetime) -> tuple[Decimal | None, Decimal | None]:
        local = now + WIB
        day_start = (local.replace(hour=0, minute=0, second=0, microsecond=0) - WIB).isoformat()
        first = self.connection.execute(
            "SELECT equity FROM pnl_snapshots WHERE at >= ? ORDER BY at, rowid LIMIT 1",
            (day_start,),
        ).fetchone()
        peak = self.connection.execute(
            "SELECT equity FROM pnl_snapshots ORDER BY CAST(equity AS REAL) DESC LIMIT 1"
        ).fetchone()
        return (from_db(first[0]) if first else None), (from_db(peak[0]) if peak else None)

    # --- internal --------------------------------------------------------------------------

    def _now(self) -> str:
        return self._clock().isoformat()

    def _status(self, conn: sqlite3.Connection, order_id: str) -> OrderStatus:
        row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise LookupError(f"order {order_id} not found")
        return cast("OrderStatus", row[0])

    def _event(
        self,
        conn: sqlite3.Connection,
        order_id: str,
        current: OrderStatus | None,
        target: OrderStatus,
        payload: dict[str, object],
    ) -> None:
        conn.execute(
            "INSERT INTO order_events (id, order_id, from_status, to_status, payload_json, at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                uuid.uuid4().hex,
                order_id,
                current,
                target,
                json.dumps(payload, default=str),
                self._now(),
            ),
        )

    def _raw_fill_totals(
        self, conn: sqlite3.Connection, order_id: str
    ) -> tuple[Decimal, Decimal, Decimal | None]:
        row = conn.execute(
            "SELECT filled_qty, net_qty, avg_price FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        return from_db(row[0]), from_db(row[1]), from_db_optional(row[2])

    def _add_dust(
        self, conn: sqlite3.Connection, position: Position, dust: Decimal, cost: Decimal
    ) -> None:
        key = position_id(position.venue, position.symbol)
        row = conn.execute(
            "SELECT dust_qty, dust_cost FROM positions WHERE id = ?", (key,)
        ).fetchone()
        old_qty = from_db(row[0]) if row else _ZERO
        old_cost = from_db(row[1]) if row else _ZERO
        if old_qty > 0 and old_cost <= 0 and dust > 0:
            # Dust warisan tanpa biaya (sebelum migrasi 0005): dinilai di harga rata-rata dust baru.
            old_cost = old_qty * cost / dust
        qty = old_qty + dust
        total_cost = old_cost + cost
        conn.execute(
            "UPDATE positions SET dust_qty = ?, dust_cost = ? WHERE id = ?",
            (to_db(qty), to_db(total_cost), key),
        )

    def take_dust(
        self, conn: sqlite3.Connection, venue: str, symbol: str
    ) -> tuple[Decimal, Decimal]:
        """Ambil (qty, biaya) dust dan nolkan; dipakai saat entry baru menggabungkannya (#50)."""
        key = position_id(venue, symbol)
        row = conn.execute(
            "SELECT dust_qty, dust_cost FROM positions WHERE id = ?", (key,)
        ).fetchone()
        if row is None:
            return _ZERO, _ZERO
        conn.execute("UPDATE positions SET dust_qty = '0', dust_cost = '0' WHERE id = ?", (key,))
        return from_db(row[0]), from_db(row[1])

    def _orders(self, where: str, params: tuple[object, ...]) -> list[OrderRecord]:
        rows = self.connection.execute(_ORDER_QUERIES[where], params).fetchall()
        return [_order_record(row) for row in rows]

    def _positions(self, where: str, params: tuple[object, ...]) -> list[Position]:
        rows = self.connection.execute(_POSITION_QUERIES[where], params).fetchall()
        return [
            Position(
                venue=row[0],
                symbol=row[1],
                qty=from_db(row[2]),
                avg_entry=from_db(row[3]) if row[3] is not None else _ZERO,
                stop_price=from_db_optional(row[4]),
                stop_mode=cast("StopMode | None", row[5]),
                realized_pnl=from_db(row[6]),
                strategy_id=row[7],
                leverage=from_db_optional(row[8]),
                liquidation_price=from_db_optional(row[9]),
            )
            for row in rows
        ]


_ORDER_SELECT = (
    "SELECT o.id, o.intent_id, o.client_order_id, o.role, o.status, i.venue, i.symbol,"
    " i.side, i.type, o.qty, o.filled_qty, o.net_qty, o.avg_price, o.price_ref,"
    " i.limit_price, i.trigger_price, i.reduce_only, i.origin, i.strategy_id,"
    " i.attached_stop_loss, o.created_at, i.leverage"
    " FROM orders o JOIN order_intents i ON i.id = o.intent_id WHERE "
)
_ACTIVE_SQL = "o.status IN (" + ",".join(f"'{s}'" for s in sorted(ACTIVE)) + ")"
# Query dirakit sekali dari potongan literal di modul ini; nilai selalu lewat parameter.
_ORDER_QUERIES = {
    cond: _ORDER_SELECT + cond + " ORDER BY o.created_at, o.rowid"
    for cond in (
        "o.client_order_id = ?",
        "o.id = ?",
        "o.status = ?",
        _ACTIVE_SQL,
        _ACTIVE_SQL + " AND i.venue = ?",
    )
}
_POSITION_SELECT = (
    "SELECT venue, symbol, qty, avg_entry, stop_price, stop_mode, realized_pnl, strategy_id,"
    " leverage, liquidation_price FROM positions WHERE "
)
_POSITION_QUERIES = {
    cond: _POSITION_SELECT + cond + " ORDER BY id"
    for cond in ("venue = ? AND symbol = ?", "CAST(qty AS REAL) != 0")
}


def _order_record(row: tuple[object, ...]) -> OrderRecord:
    def dec(index: int) -> Decimal:
        return from_db(str(row[index]))

    def opt(index: int) -> Decimal | None:
        return from_db_optional(cast("str | None", row[index]))

    return OrderRecord(
        id=str(row[0]),
        intent_id=str(row[1]),
        client_order_id=str(row[2]),
        role=cast("OrderRole", row[3]),
        status=cast("OrderStatus", row[4]),
        venue=str(row[5]),
        symbol=str(row[6]),
        side=cast("Side", row[7]),
        type=cast("OrderType", row[8]),
        qty=dec(9),
        filled_qty=dec(10),
        net_qty=dec(11),
        avg_price=opt(12),
        price_ref=opt(13),
        limit_price=opt(14),
        trigger_price=opt(15),
        reduce_only=bool(row[16]),
        origin=str(row[17]),
        strategy_id=cast("str | None", row[18]),
        attached_stop_loss=opt(19),
        created_at=datetime.fromisoformat(str(row[20])),
        leverage=opt(21),
    )
