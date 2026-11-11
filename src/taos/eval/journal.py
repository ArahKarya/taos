"""Bacaan evaluasi dari trades.db (FR-EVAL-02/03): trade selesai, fee, biaya LLM, kurva ekuitas.

Hanya SELECT; koneksi boleh read-only sehingga `taos report` aman dijalankan saat `taos run`
sedang menulis (WAL).
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from taos.eval.metrics import EquityPoint
from taos.journal.decimal_codec import from_db

_ZERO = Decimal(0)


@dataclass(frozen=True)
class JournalTrade:
    symbol: str
    strategy: str | None  # nama strategi, None untuk trade operator/agent bebas
    opened_at: datetime
    closed_at: datetime
    pnl: Decimal


@dataclass(frozen=True)
class CostLine:
    strategy: str | None
    trades: int
    pnl: Decimal
    llm_cost: Decimal


# Filter strategi berdasarkan NAMA (semua versinya ikut); NULL = tanpa filter. Query literal,
# nilai selalu lewat parameter.
def _scope(strategy: str | None) -> tuple[str | None, str | None]:
    return strategy, strategy


_CLOSED_TRADES = (
    "SELECT t.symbol, s.name, t.opened_at, t.closed_at, t.realized_pnl FROM trades t"
    " LEFT JOIN strategies s ON s.id = t.strategy_id"
    " WHERE t.closed_at IS NOT NULL AND t.closed_at >= ?"
    " AND (? IS NULL OR t.strategy_id IN (SELECT id FROM strategies WHERE name = ?))"
    " ORDER BY t.closed_at, t.rowid"
)
_OPEN_TRADES = (
    "SELECT COUNT(*) FROM trades WHERE closed_at IS NULL"
    " AND (? IS NULL OR strategy_id IN (SELECT id FROM strategies WHERE name = ?))"
)
_FEES = (
    "SELECT i.symbol, f.fee, f.fee_asset, f.price FROM fills f"
    " JOIN orders o ON o.id = f.order_id JOIN order_intents i ON i.id = o.intent_id"
    " WHERE f.at >= ?"
    " AND (? IS NULL OR i.strategy_id IN (SELECT id FROM strategies WHERE name = ?))"
)
# B56: fee jaringan transaksi on-chain gagal yang sudah dibukukan (dalam quote simbolnya).
_TX_FEES = (
    "SELECT t.amount FROM tx_fees t LEFT JOIN orders o ON o.id = t.order_id"
    " LEFT JOIN order_intents i ON i.id = o.intent_id"
    " WHERE t.booked_at IS NOT NULL AND t.at >= ?"
    " AND (? IS NULL OR i.strategy_id IN (SELECT id FROM strategies WHERE name = ?))"
)
_LLM_COSTS = (
    "SELECT cost_usd, priced FROM llm_costs WHERE at >= ?"
    " AND (? IS NULL OR strategy_id IN (SELECT id FROM strategies WHERE name = ?))"
)


def closed_trades(
    conn: sqlite3.Connection, *, since: datetime, strategy: str | None = None
) -> list[JournalTrade]:
    rows = conn.execute(_CLOSED_TRADES, (since.isoformat(), *_scope(strategy))).fetchall()
    return [
        JournalTrade(r[0], r[1], datetime.fromisoformat(r[2]), datetime.fromisoformat(r[3]),
                     from_db(r[4]))
        for r in rows
    ]  # fmt: skip


def open_trade_count(conn: sqlite3.Connection, *, strategy: str | None = None) -> int:
    row = conn.execute(_OPEN_TRADES, _scope(strategy)).fetchone()
    return int(row[0]) if row else 0


def fees(conn: sqlite3.Connection, *, since: datetime, strategy: str | None = None) -> Decimal:
    """Fee dalam quote; fee beli spot dalam base asset dinilai di harga fill-nya. Termasuk fee
    transaksi on-chain gagal yang sudah dibukukan OMS (B56)."""
    rows = conn.execute(_FEES, (since.isoformat(), *_scope(strategy))).fetchall()
    total = _ZERO
    for symbol, fee, asset, price in rows:
        base = str(symbol).split("/", 1)[0]
        total += from_db(fee) * from_db(price) if asset == base else from_db(fee)
    rows = conn.execute(_TX_FEES, (since.isoformat(), *_scope(strategy))).fetchall()
    return total + sum((from_db(r[0]) for r in rows), _ZERO)


def llm_cost(
    conn: sqlite3.Connection, *, since: datetime, strategy: str | None = None
) -> tuple[Decimal, int]:
    """(biaya yang dihargai, jumlah panggilan tanpa harga) sejak `since`."""
    rows = conn.execute(_LLM_COSTS, (since.isoformat(), *_scope(strategy))).fetchall()
    total = sum((from_db(cost) for cost, priced in rows if priced), _ZERO)
    return total, sum(1 for _cost, priced in rows if not priced)


def by_strategy(conn: sqlite3.Connection, *, since: datetime) -> list[CostLine]:
    """Trade, PnL, dan biaya LLM per strategi; biaya tanpa strategi (chat) di baris None."""
    lines: dict[str | None, CostLine] = {}
    for trade in closed_trades(conn, since=since):
        line = lines.get(trade.strategy, CostLine(trade.strategy, 0, _ZERO, _ZERO))
        lines[trade.strategy] = CostLine(
            trade.strategy, line.trades + 1, line.pnl + trade.pnl, line.llm_cost
        )
    rows = conn.execute(
        "SELECT s.name, c.cost_usd FROM llm_costs c LEFT JOIN strategies s ON s.id = c.strategy_id"
        " WHERE c.at >= ? AND c.priced = 1",
        (since.isoformat(),),
    ).fetchall()
    for name, cost in rows:
        line = lines.get(name, CostLine(name, 0, _ZERO, _ZERO))
        lines[name] = CostLine(name, line.trades, line.pnl, line.llm_cost + from_db(cost))
    return sorted(lines.values(), key=lambda line: (line.strategy is None, line.strategy or ""))


_ACTIVE_STRATEGIES = (
    "SELECT DISTINCT name FROM strategies WHERE id IN ("
    " SELECT strategy_id FROM signals WHERE created_at >= ?"
    " UNION SELECT strategy_id FROM trades WHERE opened_at >= ? OR closed_at >= ?"
    " UNION SELECT strategy_id FROM llm_costs WHERE at >= ?)"
    " ORDER BY name"
)


def active_strategies(conn: sqlite3.Connection, *, since: datetime) -> list[str]:
    """Nama strategi yang punya sinyal, trade, atau biaya LLM sejak `since` (FR-EVAL-04)."""
    stamp = since.isoformat()
    return [str(row[0]) for row in conn.execute(_ACTIVE_STRATEGIES, (stamp,) * 4)]


def equity_curve(conn: sqlite3.Connection, *, since: datetime) -> list[EquityPoint]:
    rows = conn.execute(
        "SELECT at, equity FROM pnl_snapshots WHERE at >= ? ORDER BY at, rowid",
        (since.isoformat(),),
    ).fetchall()
    return [EquityPoint(datetime.fromisoformat(at), from_db(equity)) for at, equity in rows]


def first_activity(conn: sqlite3.Connection) -> datetime | None:
    row = conn.execute(
        "SELECT MIN(at) FROM (SELECT MIN(at) AS at FROM pnl_snapshots"
        " UNION ALL SELECT MIN(opened_at) FROM trades)"
    ).fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None
