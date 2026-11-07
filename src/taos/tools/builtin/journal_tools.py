"""Toolset `journal`: cari dan baca riwayat trade (S4: "kenapa beli SOL tadi pagi?").

Rationale di journal ditulis oleh agent dan bisa berasal dari konten eksternal, jadi hasilnya
ditandai untrusted (NFR-10).
"""

import re
import sqlite3
from typing import cast

from taos.tools.builtin.trading_context import TradingContext
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "journal"
MAX_RESULTS = 20
_WORD = re.compile(r"[\w/.-]+", re.UNICODE)
_HEX_ID = re.compile(r"[0-9a-f]{32}")
_DASHED_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def display_id(value: object) -> object:
    """Id uuid hex ditampilkan bertanda hubung.

    Redaksi hasil tool menyamarkan string alfanumerik >= 32 karakter (bentuk token); tanpa tanda
    hubung, agent tidak bisa merujuk trade dari hasil pencarian.
    """
    if isinstance(value, str) and _HEX_ID.fullmatch(value):
        return f"{value[:8]}-{value[8:12]}-{value[12:16]}-{value[16:20]}-{value[20:]}"
    return value


def normalise_ref(ref: str) -> str:
    return ref.replace("-", "") if _DASHED_ID.fullmatch(ref) else ref


def fts_query(text: str) -> str:
    """Ubah teks bebas menjadi query FTS5 yang aman: setiap kata menjadi frasa, digabung OR."""
    words = _WORD.findall(text)[:12]
    if not words:
        raise ValueError("query must contain at least one word")
    return " OR ".join('"' + word.replace('"', "") + '"' for word in words)


def register_journal_tools(registry: ToolRegistry, ctx: TradingContext) -> None:
    oms = ctx.oms

    def search_trades(query: str, limit: int = 10) -> list[dict[str, object]]:
        with oms.lock:
            rows = oms.journal.connection.execute(
                "SELECT source, source_id, snippet(trades_fts, 0, '[', ']', '...', 12)"
                " FROM trades_fts WHERE trades_fts MATCH ? ORDER BY rank LIMIT ?",
                (fts_query(query), min(limit, MAX_RESULTS)),
            ).fetchall()
        return [{"source": r[0], "id": display_id(r[1]), "snippet": r[2]} for r in rows]

    def get_trade(id: str) -> dict[str, object]:
        with oms.lock:
            return _trade_chain(oms.journal.connection, normalise_ref(id.strip()))

    for name, description, properties, required, handler in (
        (
            "search_trades",
            "Full-text search over trade rationales (signals and order intents).",
            {
                "query": {"type": "string", "minLength": 1, "maxLength": 200},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_RESULTS},
            },
            ["query"],
            search_trades,
        ),
        (
            "get_trade",
            "Full chain for an intent id, order id, or client_order_id: "
            "signal, intent, risk decisions, orders, and fills.",
            {"id": {"type": "string", "minLength": 1}},
            ["id"],
            get_trade,
        ),
    ):
        registry.register(
            ToolEntry(
                name=name,
                toolset=TOOLSET,
                description=description,
                schema={
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                handler=handler,
                untrusted_output=True,
            )
        )


def _trade_chain(conn: sqlite3.Connection, ref: str) -> dict[str, object]:
    row = conn.execute(
        "SELECT i.id FROM order_intents i WHERE i.id = ?"
        " UNION SELECT o.intent_id FROM orders o WHERE o.id = ? OR o.client_order_id = ?",
        (ref, ref, ref),
    ).fetchone()
    if row is None:
        raise ValueError(f"no trade found for {ref!r}")
    intent_id = str(row[0])
    intent = conn.execute(
        "SELECT symbol, side, type, qty, limit_price, trigger_price, attached_stop_loss,"
        " reduce_only, origin, rationale, signal_id, created_at FROM order_intents WHERE id = ?",
        (intent_id,),
    ).fetchone()
    keys = (
        "symbol",
        "side",
        "type",
        "qty",
        "limit_price",
        "trigger_price",
        "stop_loss",
        "reduce_only",
        "origin",
        "rationale",
        "signal_id",
        "created_at",
    )
    decisions = conn.execute(
        "SELECT decision, failed_check, failure_category, decided_at FROM risk_decisions"
        " WHERE intent_id = ? ORDER BY decided_at",
        (intent_id,),
    ).fetchall()
    orders = conn.execute(
        "SELECT id, client_order_id, role, status, qty, filled_qty, avg_price FROM orders"
        " WHERE intent_id = ? ORDER BY created_at",
        (intent_id,),
    ).fetchall()
    order_ids = [o[0] for o in orders]
    marks = ",".join("?" for _ in order_ids) or "''"
    fills = conn.execute(
        f"SELECT order_id, qty, price, fee, fee_asset, at FROM fills WHERE order_id IN ({marks})"  # noqa: S608
        " ORDER BY at",
        order_ids,
    ).fetchall()
    return _displayed(
        {
            "intent_id": intent_id,
            "intent": dict(zip(keys, intent, strict=True)),
            "decisions": [
                dict(zip(("decision", "failed_check", "category", "at"), d, strict=True))
                for d in decisions
            ],
            "orders": [
                dict(
                    zip(
                        (
                            "id",
                            "client_order_id",
                            "role",
                            "status",
                            "qty",
                            "filled_qty",
                            "avg_price",
                        ),
                        o,
                        strict=True,
                    )
                )
                for o in orders
            ],
            "fills": [
                dict(zip(("order_id", "qty", "price", "fee", "fee_asset", "at"), f, strict=True))
                for f in fills
            ],
        }
    )


def _displayed(chain: dict[str, object]) -> dict[str, object]:
    return {key: _walk(value) for key, value in chain.items()}


def _walk(item: object) -> object:
    if isinstance(item, dict):
        mapping = cast("dict[str, object]", item)
        return {key: _walk(value) for key, value in mapping.items()}
    if isinstance(item, list):
        return [_walk(value) for value in cast("list[object]", item)]
    return display_id(item)
