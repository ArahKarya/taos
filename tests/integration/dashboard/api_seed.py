"""Data tambahan untuk test API v1 (U1): trade tertutup dengan fill, job penjadwal, fee tertunda."""

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from taos.config.profile import ProfilePaths
from taos.journal import db
from tests.integration.dashboard.seed import FIXED_NOW, seed_board, seed_journal

FILLED_ENTRY = "entry-order-0001"
CLOSE_ORDER = "close-order-0001"


def _at(minutes: int) -> str:
    return (FIXED_NOW - timedelta(minutes=minutes)).isoformat()


def _order(  # noqa: PLR0913, PLR0917 - kolom order uji
    conn: Any, order_id: str, side: str, role: str, price: str, minutes: int
) -> None:
    intent = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO order_intents (id, venue, symbol, side, type, qty, origin, session_id,"
        " message_id, created_at) VALUES (?, 'paper', 'BTC/USDT', ?, 'market', '0.01', 'agent',"
        " 's', 'm', ?)",
        (intent, side, _at(minutes)),
    )
    conn.execute(
        "INSERT INTO orders (id, intent_id, role, client_order_id, status, qty, filled_qty,"
        " net_qty, avg_price, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'FILLED', '0.01', '0.01', '0.01', ?, ?, ?)",
        (order_id, intent, role, "c-" + order_id, price, _at(minutes), _at(minutes)),
    )
    conn.execute(
        "INSERT INTO fills (id, order_id, venue, venue_fill_id, qty, price, fee, fee_asset, at)"
        " VALUES (?, ?, 'paper', ?, '0.01', ?, ?, 'USDT', ?)",
        (
            uuid.uuid4().hex,
            order_id,
            uuid.uuid4().hex,
            price,
            "0.0009" if side == "buy" else "0.0011",
            _at(minutes),
        ),
    )


def seed_api(paths: ProfilePaths) -> None:
    seed_journal(paths)
    seed_board(paths)
    conn = db.open_database(paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            _order(conn, FILLED_ENTRY, "buy", "entry", "100", 120)
            _order(conn, CLOSE_ORDER, "sell", "close", "110", 60)
            conn.execute(
                "INSERT INTO trades (id, venue, symbol, entry_order_id, opened_at, closed_at,"
                " realized_at_open, realized_pnl) VALUES ('t1', 'paper', 'BTC/USDT', ?, ?, ?,"
                " '0', '0.098')",
                (FILLED_ENTRY, _at(120), _at(60)),
            )
            conn.execute(
                "INSERT INTO tx_fees (venue, tx_id, symbol, native_asset, at, recorded_at)"
                " VALUES ('paper', 'sig1', 'BTC/USDT', 'SOL', ?, ?)",
                (_at(30), _at(30)),
            )
    finally:
        conn.close()
    seed_state(paths)


def seed_state(paths: ProfilePaths) -> None:
    conn = db.open_database(paths.state_db, "state")
    try:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO scheduler_jobs VALUES ('scan:momentum', '*/15 * * * *', ?, ?)",
                (_at(-15), _at(0)),
            )
            conn.execute(
                "INSERT INTO scheduler_runs (job, slot, status, attempts, detail, started_at,"
                " finished_at) VALUES ('scan:momentum', ?, 'ok', 1, '', ?, ?)",
                (_at(0), _at(0), _at(0)),
            )
    finally:
        conn.close()


def fake_daemon(calls: list[str] | None = None) -> Callable[..., dict[str, Any]]:
    """Stand-in klien RPC: jawaban seperti daemon sungguhan (Decimal/waktu sudah string)."""

    def caller(
        _path: object, method: str, params: dict[str, object], **_kw: object
    ) -> dict[str, Any]:
        if calls is not None:
            calls.append(method)
        if method == "market":
            return {
                "venue": "paper",
                "transport": {"agent": "websocket", "guardian": "rest"},
                "quotes": [
                    {
                        "symbol": "BTC/USDT",
                        "bid": "101.2",
                        "ask": "101.3",
                        "last": "101.25",
                        "source_ts": _at(0),
                        "received_ts": _at(0),
                    }
                ],
            }
        candles = [
            {
                "open_time": (FIXED_NOW - timedelta(hours=h)).isoformat(),
                "open": "99",
                "high": "111",
                "low": "98.5",
                "close": "100",
                "volume": "12.5",
            }
            for h in (3, 2)
        ]
        return {
            "venue": "binance",
            "symbol": params["symbol"],
            "timeframe": params["timeframe"],
            "candles": candles,
        }

    return caller
