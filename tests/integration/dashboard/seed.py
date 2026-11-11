"""Profil uji dengan baris journal untuk dashboard (tulis langsung; hanya dipakai test)."""

import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from taos.config.profile import ProfilePaths, init_profile
from taos.journal import db
from taos.pipeline.board import Board
from taos.pipeline.breaker import BreakerPolicy
from taos.pipeline.model import TaskSpec

TOKEN = "dash-token-0123456789-abcdefghij"
API_KEY = "binance-key-SHOULD-NEVER-RENDER-9f8e7d"
XSS_NAME = '<script>alert("x")</script>'
XSS_RATIONALE = '<img src=x onerror=alert(1)> & "quoted"'
# Jam tetap 12:00 WIB: semua baris seed jatuh di hari trading WIB yang sama dengan "now"
# dashboard, berapa pun jam test dijalankan (sebelumnya flaky di 00:00-00:30 WIB).
FIXED_NOW = datetime(2026, 11, 11, 5, 0, tzinfo=UTC)


def make_profile(name: str, *, token: str | None = TOKEN, config: str = "") -> ProfilePaths:
    paths = init_profile(name).paths
    paths.config.write_text(
        config or "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n",
        encoding="utf-8",
    )
    paths.env.write_text(f"BINANCE_API_KEY={API_KEY}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    if token is not None:
        write_token(paths, token)
    return paths


def token_file(paths: ProfilePaths) -> Path:
    return paths.root / "dashboard.token"


def write_token(paths: ProfilePaths, token: str, mode: int = 0o600) -> Path:
    path = token_file(paths)
    path.write_text(token + "\n", encoding="utf-8")
    path.chmod(mode)
    return path


XSS_PROPOSAL = 'Watch BTC <script>alert("p")</script> & wait'
XSS_TRIGGER = "cli:<b>bold</b>"


def seed_board(paths: ProfilePaths) -> None:
    """Satu run selesai dengan usulan sintesis, satu run gagal yang membuka pemutus analis."""
    moment = [FIXED_NOW - timedelta(minutes=90)]
    policy = BreakerPolicy(1, timedelta(hours=1), timedelta(hours=2))
    board = Board.open(paths.state_db, clock=lambda: moment[0], policy=policy)
    try:
        specs = [TaskSpec("scan", "market_scan"),
                 TaskSpec("final", "synthesis", after=("scan",))]  # fmt: skip
        assert board.create_run("scan-brief", specs, trigger=XSS_TRIGGER) is not None
        for kind, result in (("market_scan", {"top": ["BTC/USDT"]}),
                             ("synthesis", {"proposal": XSS_PROPOSAL})):  # fmt: skip
            claim = board.claim("w", (kind,), lease=timedelta(minutes=5))
            assert claim is not None
            assert board.complete(claim, result)
        moment[0] = FIXED_NOW - timedelta(minutes=10)
        brief = [TaskSpec("ta1", "analyst_brief", max_attempts=1)]
        assert board.create_run("brief-only", brief, trigger="schedule:x") is not None
        claim = board.claim("w", ("analyst_brief",), lease=timedelta(minutes=5))
        assert claim is not None
        board.fail(claim, "child timed out")
    finally:
        board.close()


def _now(offset_min: int = 0) -> str:
    return (FIXED_NOW - timedelta(minutes=offset_min)).isoformat()


def _id() -> str:
    return uuid.uuid4().hex


def seed_journal(paths: ProfilePaths, *, strategy_name: str = "momentum") -> None:
    conn = db.open_database(paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            strategy = _id()
            conn.execute(
                "INSERT INTO strategies VALUES (?, ?, '1.0.0', 'active', 0, 'operator', ?)",
                (strategy, strategy_name, _now()),
            )
            _seed_signal(conn, strategy, XSS_RATIONALE, rejected=True)
            _seed_signal(conn, strategy, "breakout", rejected=False)
            _seed_orders(conn)
            _seed_state(conn)
    finally:
        conn.close()


def _seed_signal(
    conn: sqlite3.Connection, strategy: str, rationale: str, *, rejected: bool
) -> None:
    signal, intent = _id(), _id()
    conn.execute(
        "INSERT INTO signals (id, strategy_id, symbol, venue, direction, strength, rationale,"
        " source, session_id, message_id, idempotency_key, created_at)"
        " VALUES (?, ?, 'BTC/USDT', 'paper', 'long', '0.7', ?, 'scan', 's', 'm', ?, ?)",
        (signal, strategy, rationale, _id(), _now(5)),
    )
    conn.execute(
        "INSERT INTO order_intents (id, signal_id, strategy_id, venue, symbol, side, type, qty,"
        " attached_stop_loss, origin, rationale, session_id, message_id, created_at)"
        " VALUES (?, ?, ?, 'paper', 'BTC/USDT', 'buy', 'market', '0.01', '95', 'agent', ?,"
        " 's', 'm', ?)",
        (intent, signal, strategy, rationale, _now(5)),
    )
    details = [{"check": "R9", "detail": "exposure 41% > 40%"}] if rejected else []
    conn.execute(
        "INSERT INTO risk_decisions VALUES (?, ?, ?, ?, ?, ?, 'h', ?)",
        (
            _id(),
            intent,
            "rejected" if rejected else "approved",
            "R9" if rejected else None,
            "policy" if rejected else None,
            json.dumps(details),
            _now(5),
        ),
    )


def _seed_orders(conn: sqlite3.Connection) -> None:
    stop_intent = _id()
    conn.execute(
        "INSERT INTO order_intents (id, venue, symbol, side, type, qty, trigger_price, reduce_only,"
        " origin, session_id, message_id, created_at)"
        " VALUES (?, 'paper', 'BTC/USDT', 'sell', 'stop_market', '0.01', '95', 1, 'agent',"
        " 's', 'm', ?)",
        (stop_intent, _now(4)),
    )
    conn.execute(
        "INSERT INTO orders (id, intent_id, role, client_order_id, status, qty, filled_qty,"
        " net_qty, created_at, updated_at)"
        " VALUES (?, ?, 'protective_stop', ?, 'SUBMITTED', '0.01', '0', '0', ?, ?)",
        (_id(), stop_intent, _id(), _now(4), _now(4)),
    )


def _seed_state(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO positions (id, venue, symbol, qty, dust_qty, avg_entry, stop_price,"
        " stop_mode, realized_pnl, unrealized_pnl, updated_at)"
        " VALUES ('paper:BTC/USDT', 'paper', 'BTC/USDT', '0.01', '0', '100.5', '95', 'native',"
        " '0', '0', ?)",
        (_now(),),
    )
    conn.execute(
        "INSERT INTO positions (id, venue, symbol, qty, dust_qty, avg_entry, stop_price,"
        " stop_mode, realized_pnl, unrealized_pnl, leverage, liquidation_price, updated_at)"
        " VALUES ('hl:ETH/USDC:USDC', 'hl', 'ETH/USDC:USDC', '-0.5', '0', '2000', '2100',"
        " 'native', '0', '0', '3', '2600.25', ?)",
        (_now(),),
    )
    for minutes, equity in ((30, "1000"), (20, "1100"), (10, "1045.50")):
        conn.execute(
            "INSERT INTO pnl_snapshots VALUES (?, 'demo', ?, '0', '0', '0', ?)",
            (_id(), equity, _now(minutes)),
        )
    conn.execute(
        "INSERT INTO kill_switch_events VALUES (?, 'venue', 'hl', 'kill', 'on', 'R15',"
        " 'breaker', ?)",
        (_id(), _now(3)),
    )
    conn.execute(
        "INSERT INTO reconciliations VALUES (?, 'paper', 'mismatch', ?, '[]', ?)",
        (_id(), json.dumps([{"asset": "BTC", "diff": "0.001"}]), _now(2)),
    )
    conn.execute(
        "INSERT INTO llm_costs (id, session_id, model, task, input_tokens, output_tokens,"
        " cost_usd, at) VALUES (?, 's', 'm', 'scan', 10, 10, '0.1234', ?)",
        (_id(), _now(1)),
    )
