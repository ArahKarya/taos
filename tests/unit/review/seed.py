"""Bahan uji: baris trade tertutup lengkap (intent, order, fill) di trades.db sementara."""

import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from taos.journal import db

T0 = datetime(2026, 11, 10, 8, 0, tzinfo=UTC)


def open_trades(path: Path) -> sqlite3.Connection:
    return db.open_database(path / "trades.db", "trades")


def _id() -> str:
    return uuid.uuid4().hex


def strategy(conn: sqlite3.Connection, name: str) -> str:
    found = conn.execute("SELECT id FROM strategies WHERE name = ?", (name,)).fetchone()
    if found:
        return str(found[0])
    sid = _id()
    conn.execute(
        "INSERT INTO strategies VALUES (?, ?, '1.0.0', 'active', 0, 'operator', ?)",
        (sid, name, T0.isoformat()),
    )
    return sid


def _order(  # noqa: PLR0913 - bahan uji
    conn: sqlite3.Connection, *, role: str, side: str, qty: str, price: str | None,
    origin: str, at: datetime, parent: str | None = None, stop: str | None = None,
    trigger: str | None = None, strat: str | None = None,
) -> str:  # fmt: skip
    intent, order = _id(), _id()
    conn.execute(
        "INSERT INTO order_intents (id, strategy_id, venue, symbol, side, type, qty,"
        " trigger_price, attached_stop_loss, origin, session_id, message_id, created_at)"
        " VALUES (?, ?, 'paper', 'BTC/USDT', ?, 'market', ?, ?, ?, ?, 's', 'm', ?)",
        (intent, strat, side, qty, trigger, stop, origin, at.isoformat()),
    )
    conn.execute(
        "INSERT INTO orders (id, intent_id, parent_order_id, role, client_order_id, status, qty,"
        " filled_qty, net_qty, avg_price, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'FILLED', ?, ?, ?, ?, ?, ?)",
        (order, intent, parent, role, _id(), qty, qty, qty, price, at.isoformat(), at.isoformat()),
    )
    if price is not None:
        conn.execute(
            "INSERT INTO fills VALUES (?, ?, 'paper', ?, ?, ?, '0', 'USDT', ?)",
            (_id(), order, _id(), qty, price, at.isoformat()),
        )
    return order


def add_trade(  # noqa: PLR0913 - bahan uji
    conn: sqlite3.Connection, *, name: str | None = "ema-trend", side: str = "buy",
    qty: str = "1", entry: str = "100", exit_price: str = "110", pnl: str = "10",
    stop: str | None = "95", opened_min: int = 0, held_min: int = 60,
    exit_role: str = "close", exit_origin: str = "agent", closed: bool = True,
) -> str:  # fmt: skip
    opened = T0 + timedelta(minutes=opened_min)
    done = opened + timedelta(minutes=held_min)
    strat = strategy(conn, name) if name else None
    entry_order = _order(conn, role="entry", side=side, qty=qty, price=entry, origin="agent",
                         at=opened, stop=stop, strat=strat)  # fmt: skip
    leave = "sell" if side == "buy" else "buy"
    if closed:
        _order(conn, role=exit_role, side=leave, qty=qty, price=exit_price,
               origin=exit_origin, at=done, strat=strat)  # fmt: skip
    trade = _id()
    conn.execute(
        "INSERT INTO trades (id, venue, symbol, strategy_id, entry_order_id, opened_at,"
        " closed_at, realized_at_open, realized_pnl) VALUES (?, 'paper', 'BTC/USDT', ?, ?, ?, ?,"
        " '0', ?)",
        (trade, strat, entry_order, opened.isoformat(), done.isoformat() if closed else None,
         pnl if closed else None),
    )  # fmt: skip
    return trade
