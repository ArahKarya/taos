"""Jenis data journal yang bisa dicari/diekspor dan kolomnya (urutan kolom adalah kontrak ekspor).

Setiap SQL di sini literal; nilai filter selalu lewat parameter (lihat `query.py`).
"""

from dataclasses import dataclass
from typing import Literal

Database = Literal["trades", "state"]


@dataclass(frozen=True)
class KindSpec:
    database: Database
    columns: tuple[str, ...]
    select: str  # SELECT <kolom sesuai urutan `columns`> FROM ... (tanpa WHERE)
    time: str  # ekspresi waktu untuk --from/--to dan urutan
    symbol: str | None = None
    strategy: str | None = None  # ekspresi nama strategi
    text: str | None = None  # ekspresi teks untuk --text
    decimals: frozenset[str] = frozenset()
    times: frozenset[str] = frozenset()


KINDS: dict[str, KindSpec] = {
    "orders": KindSpec(
        "trades",
        ("id", "created_at", "updated_at", "venue", "symbol", "strategy", "strategy_version",
         "role", "side", "type", "status", "qty", "filled_qty", "net_qty", "avg_price",
         "price_ref", "client_order_id", "venue_order_id", "intent_id", "parent_order_id"),
        "SELECT o.id, o.created_at, o.updated_at, i.venue, i.symbol, s.name, s.version, o.role,"
        " i.side, i.type, o.status, o.qty, o.filled_qty, o.net_qty, o.avg_price, o.price_ref,"
        " o.client_order_id, o.venue_order_id, o.intent_id, o.parent_order_id FROM orders o"
        " JOIN order_intents i ON i.id = o.intent_id"
        " LEFT JOIN strategies s ON s.id = i.strategy_id",
        "o.created_at", "i.symbol", "s.name", "i.rationale",
        frozenset({"qty", "filled_qty", "net_qty", "avg_price", "price_ref"}),
        frozenset({"created_at", "updated_at"}),
    ),
    "fills": KindSpec(
        "trades",
        ("id", "at", "venue", "symbol", "strategy", "strategy_version", "side", "qty", "price",
         "fee", "fee_asset", "order_id", "venue_fill_id"),
        "SELECT f.id, f.at, f.venue, i.symbol, s.name, s.version, i.side, f.qty, f.price, f.fee,"
        " f.fee_asset, f.order_id, f.venue_fill_id FROM fills f"
        " JOIN orders o ON o.id = f.order_id JOIN order_intents i ON i.id = o.intent_id"
        " LEFT JOIN strategies s ON s.id = i.strategy_id",
        "f.at", "i.symbol", "s.name", "i.rationale",
        frozenset({"qty", "price", "fee"}),
        frozenset({"at"}),
    ),
    "signals": KindSpec(
        "trades",
        ("id", "created_at", "venue", "symbol", "strategy", "strategy_version", "direction",
         "strength", "source", "rationale", "session_id", "message_id", "idempotency_key"),
        "SELECT g.id, g.created_at, g.venue, g.symbol, s.name, s.version, g.direction, g.strength,"
        " g.source, g.rationale, g.session_id, g.message_id, g.idempotency_key FROM signals g"
        " LEFT JOIN strategies s ON s.id = g.strategy_id",
        "g.created_at", "g.symbol", "s.name", "g.rationale",
        frozenset({"strength"}),
        frozenset({"created_at"}),
    ),
    "decisions": KindSpec(
        "trades",
        ("id", "decided_at", "venue", "symbol", "strategy", "strategy_version", "side",
         "decision", "failed_check", "failure_category", "config_hash", "details_json",
         "intent_id"),
        "SELECT d.id, d.decided_at, i.venue, i.symbol, s.name, s.version, i.side, d.decision,"
        " d.failed_check, d.failure_category, d.config_hash, d.details_json, d.intent_id"
        " FROM risk_decisions d JOIN order_intents i ON i.id = d.intent_id"
        " LEFT JOIN strategies s ON s.id = i.strategy_id",
        "d.decided_at", "i.symbol", "s.name",
        "COALESCE(d.failed_check, '') || ' ' || d.details_json || ' ' || i.rationale",
        frozenset(),
        frozenset({"decided_at"}),
    ),
    "trades": KindSpec(
        "trades",
        ("id", "opened_at", "closed_at", "venue", "symbol", "strategy", "strategy_version",
         "realized_pnl", "realized_at_open", "entry_order_id"),
        "SELECT t.id, t.opened_at, t.closed_at, t.venue, t.symbol, s.name, s.version,"
        " t.realized_pnl, t.realized_at_open, t.entry_order_id FROM trades t"
        " LEFT JOIN strategies s ON s.id = t.strategy_id",
        "t.opened_at", "t.symbol", "s.name", None,
        frozenset({"realized_pnl", "realized_at_open"}),
        frozenset({"opened_at", "closed_at"}),
    ),
    "kill": KindSpec(
        "trades",
        ("id", "at", "scope", "venue", "mode", "action", "trigger", "actor"),
        "SELECT k.id, k.at, k.scope, k.venue, k.mode, k.action, k.trigger, k.actor"
        " FROM kill_switch_events k",
        "k.at", None, None, "k.trigger || ' ' || k.actor || ' ' || COALESCE(k.venue, '')",
        frozenset(),
        frozenset({"at"}),
    ),
    # Catatan memori (state.db): satu baris per entri array JSON.
    "notes": KindSpec(
        "state",
        ("kind", "position", "updated_at", "entry"),
        "SELECT n.kind, j.key, n.updated_at, j.value FROM memory_notes n, json_each(n.entries) j",
        "n.updated_at", None, None, "j.value",
        frozenset(),
        frozenset({"updated_at"}),
    ),
}  # fmt: skip
