"""Trade tertutup dari ledger `trades` (hanya baca) untuk tinjauan operator.

Satu query untuk trade + stop awal, satu query gabungan untuk fill keluar (harga rata-rata dan
alasan keluar dari order penutup terakhir). Hasil berupa objek beku; tidak ada yang ditulis.
"""

import sqlite3
from collections import defaultdict
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

from taos.journal.decimal_codec import from_db

MAX_LIMIT = 200
_ZERO = Decimal(0)

# Stop awal: yang menempel di intent entry, atau pemicu order protective_stop anak entry.
_TRADES = (
    "SELECT t.id, t.venue, t.symbol, st.name, i.side, o.filled_qty, o.avg_price, t.opened_at,"
    " t.closed_at, t.realized_pnl, COALESCE(i.attached_stop_loss, (SELECT si.trigger_price"
    "  FROM orders so JOIN order_intents si ON si.id = so.intent_id"
    "  WHERE so.parent_order_id = o.id AND so.role = 'protective_stop'"
    "  ORDER BY so.created_at, so.rowid LIMIT 1))"
    " FROM trades t JOIN orders o ON o.id = t.entry_order_id"
    " JOIN order_intents i ON i.id = o.intent_id LEFT JOIN strategies st ON st.id = t.strategy_id"
    " WHERE t.closed_at IS NOT NULL ORDER BY t.closed_at DESC, t.rowid DESC LIMIT ?"
)
_EXITS = (
    "SELECT t.id, i.side, f.qty, f.price, o.role, i.origin FROM trades t"
    " JOIN fills f ON f.venue = t.venue AND f.at >= t.opened_at AND f.at <= t.closed_at"
    " JOIN orders o ON o.id = f.order_id"
    " JOIN order_intents i ON i.id = o.intent_id AND i.symbol = t.symbol"
    " WHERE t.id IN ({marks}) ORDER BY f.at, f.rowid"
)


@dataclass(frozen=True)
class ClosedTrade:
    id: str
    venue: str
    symbol: str
    strategy: str | None
    side: Literal["long", "short"]
    qty: Decimal
    entry_price: Decimal | None
    exit_price: Decimal | None
    stop: Decimal | None
    opened_at: datetime
    closed_at: datetime
    pnl: Decimal
    r_multiple: Decimal | None
    exit_reason: str

    @property
    def hold(self) -> timedelta:
        return self.closed_at - self.opened_at


@contextmanager
def open_readonly(path: Path, *, timeout_s: float = 2.0) -> Generator[sqlite3.Connection]:
    """Koneksi hanya-baca singkat ke trades.db untuk daemon: bacaan tinjauan tidak boleh memakai
    lock order-flow OMS (WAL: pembaca tidak menghalangi penulis dan sebaliknya)."""
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=timeout_s)
    try:
        conn.execute("PRAGMA query_only = ON")
        yield conn
    finally:
        conn.close()


def load_closed_trades(conn: sqlite3.Connection, *, limit: int) -> list[ClosedTrade]:
    """Trade tertutup terbaru dulu, paling banyak `limit` (1..MAX_LIMIT)."""
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_LIMIT}")
    rows = conn.execute(_TRADES, (limit,)).fetchall()
    exits = _exits(conn, [str(r[0]) for r in rows])
    return [_trade(r, exits.get(str(r[0]), [])) for r in rows]


def _exits(conn: sqlite3.Connection, ids: list[str]) -> dict[str, list[tuple[object, ...]]]:
    found: dict[str, list[tuple[object, ...]]] = defaultdict(list)
    if not ids:
        return found
    sql = _EXITS.format(marks=", ".join("?" for _ in ids))
    for row in conn.execute(sql, tuple(ids)).fetchall():
        found[str(row[0])].append(tuple(row))
    return found


def _trade(row: tuple[object, ...], legs: list[tuple[object, ...]]) -> ClosedTrade:
    tid, venue, symbol, name, entry_side, qty, avg, opened, closed, pnl, stop = row
    side: Literal["long", "short"] = "long" if entry_side == "buy" else "short"
    out = [leg for leg in legs if leg[1] != entry_side]
    entry = _dec(avg)
    stop_price = _dec(stop)
    size = from_db(str(qty))
    profit = from_db(str(pnl))
    return ClosedTrade(
        id=str(tid),
        venue=str(venue),
        symbol=str(symbol),
        strategy=None if name is None else str(name),
        side=side,
        qty=size,
        entry_price=entry,
        exit_price=_vwap(out),
        stop=stop_price,
        opened_at=datetime.fromisoformat(str(opened)),
        closed_at=datetime.fromisoformat(str(closed)),
        pnl=profit,
        r_multiple=_r_multiple(profit, size, entry, stop_price),
        exit_reason=_reason(out),
    )


def _dec(value: object) -> Decimal | None:
    return None if value is None else from_db(str(value))


def _vwap(legs: list[tuple[object, ...]]) -> Decimal | None:
    qty = sum((from_db(str(leg[2])) for leg in legs), _ZERO)
    if qty <= 0:
        return None
    return sum((from_db(str(leg[2])) * from_db(str(leg[3])) for leg in legs), _ZERO) / qty


def _reason(legs: list[tuple[object, ...]]) -> str:
    """Kode alasan dari order penutup terakhir: stop, take_profit, atau close_<asal>."""
    if not legs:
        return "unknown"
    role, origin = str(legs[-1][4]), str(legs[-1][5])
    if role in {"protective_stop", "take_profit"}:
        return "stop" if role == "protective_stop" else "take_profit"
    return f"close_{origin}"


def _r_multiple(
    pnl: Decimal, qty: Decimal, entry: Decimal | None, stop: Decimal | None
) -> Decimal | None:
    """PnL dibagi risiko awal (|entry - stop| x qty); tanpa stop yang dikenal = tidak dihitung."""
    if entry is None or stop is None:
        return None
    risk = abs(entry - stop) * qty
    return pnl / risk if risk > 0 else None
