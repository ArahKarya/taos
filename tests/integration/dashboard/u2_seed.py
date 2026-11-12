"""Data uji layar U2 (B59): audit, strategi, event, sesi agent, memori, berkas log (hanya test)."""

import hashlib
import json
import sqlite3
from datetime import timedelta

from taos.config.profile import ProfilePaths
from taos.journal import db
from tests.integration.dashboard.api_seed import seed_api
from tests.integration.dashboard.seed import FIXED_NOW

# Rahasia yang ditanam di teks bebas (nilai karangan, bentuk nyata).
SECRET_KEY = "vmPUZE6mv9SD5VNHk4HlWFsOrBGmDZ7Ei0o0QhQ5Sh2tcCHG3TxRmfU8yLj"
SHORT_SECRET = "hunter2pass"
PLANTED = (
    f"key {SECRET_KEY} BINANCE_API_SECRET={SHORT_SECRET}"
    f" https://user:{SHORT_SECRET}@example.com/x at /var/lib/taos/profiles/demo/x.db"
)
LEAKS = (SECRET_KEY, SHORT_SECRET, "/var/lib/taos")

STRATEGY = f"""---
name: momentum
description: EMA cross on BTC with regime and event filters
version: 1.2.0
status: active
created_by: operator
decision_mode: script
signals:
  - {{ type: ema_cross, fast: 12, slow: 26 }}
  - {{ type: regime, trend_ema: 200 }}
  - type: event
    role: trigger
    sources: [{{ channel: rss, url: "https://example.com/feed.xml" }}]
    topic: BTC ETF
stop: {{ type: atr_stop, period: 14, mult: 2 }}
sizing: {{ type: risk_per_trade, pct: 0.5 }}
symbols: [BTC/USDT]
timeframe: 1h
schedule: "*/15 * * * *"
risk_overrides: {{ max_position_pct: 10 }}
---
# Momentum

Enter on a fresh EMA cross. Never paste {PLANTED} here.
"""


def _at(minutes: int) -> str:
    return (FIXED_NOW - timedelta(minutes=minutes)).isoformat()


def write_skills(paths: ProfilePaths) -> str:
    folder = paths.skills / "momentum"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(STRATEGY, encoding="utf-8")
    broken = paths.skills / "broken"
    broken.mkdir(exist_ok=True)
    (broken / "SKILL.md").write_text(
        f"---\nname: broken\ndescription: {PLANTED}\n---\n", encoding="utf-8"
    )
    return hashlib.sha256((folder / "SKILL.md").read_bytes()).hexdigest()


def _trades(paths: ProfilePaths) -> None:
    conn = db.open_database(paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO order_intents (id, venue, symbol, side, type, qty, reduce_only,"
                " origin, session_id, message_id, created_at) VALUES ('op-intent', 'paper',"
                " 'BTC/USDT', 'sell', 'market', '0.01', 1, 'operator', 's', 'm', ?)",
                (_at(7),),
            )
            conn.execute(
                "INSERT INTO risk_decisions VALUES ('op-dec', 'op-intent', 'approved', NULL,"
                " NULL, '[]', 'h2', ?)",
                (_at(7),),
            )
            conn.execute(
                "INSERT INTO orders (id, intent_id, role, client_order_id, status, qty,"
                " filled_qty, net_qty, created_at, updated_at) VALUES ('op-order', 'op-intent',"
                " 'close', 'c-op', 'SUBMITTED', '0.01', '0', '0', ?, ?)",
                (_at(7), _at(7)),
            )
            for event, minutes in (("registered", 9), ("triggered", 8), ("executed", 8)):
                conn.execute(
                    "INSERT INTO guardian_events VALUES (?, 'paper:BTC/USDT', ?, '95', ?)",
                    (f"g-{event}", event, _at(minutes)),
                )
            # Kelanjutan episode mismatch (seed dasar: mismatch di -2 menit): bukan awal episode.
            conn.execute(
                "INSERT INTO reconciliations VALUES ('rec-cont', 'paper', 'mismatch', '[]',"
                " '[]', ?)",
                (_at(1),),
            )
            conn.execute(
                "INSERT INTO tx_fee_waivers VALUES ('paper', 'sig1', 'operator', ?, ?)",
                (PLANTED, _at(6)),
            )
    finally:
        conn.close()


def _sessions(conn: sqlite3.Connection) -> None:
    rows = (
        ("s-op", "operator", None, "ended", 50),
        ("s-sub", "subagent", "s-op", "ended", 49),
        ("s-hook", "webhook", None, "ended", 40),
    )
    for sid, origin, parent, status, minutes in rows:
        conn.execute(
            "INSERT INTO sessions (id, model, strategy_id, origin, parent_id, input_tokens,"
            " output_tokens, cost_usd, started_at, ended_at, profile, status)"
            " VALUES (?, 'claude-x', 'momentum', ?, ?, 100, 20, '0.0125', ?, ?, 'demo', ?)",
            (sid, origin, parent, _at(minutes), _at(minutes - 1), status),
        )
    conn.execute(
        "INSERT INTO messages (id, session_id, role, content, created_at, seq)"
        " VALUES ('m1', 's-sub', 'user', ?, ?, 1)",
        (PLANTED, _at(49)),
    )
    conn.execute(
        "INSERT INTO tool_calls (id, session_id, message_id, name, arguments_json, status,"
        " result_message_id, created_at) VALUES ('t1', 's-sub', 'm1', 'quote', ?, 'failed',"
        " 'm1', ?)",
        (json.dumps({"secret": PLANTED}), _at(49)),
    )


def _state(paths: ProfilePaths, sha: str) -> None:
    conn = db.open_database(paths.state_db, "state")
    try:
        with db.transaction(conn):
            _sessions(conn)
            conn.execute(
                "INSERT INTO strategy_curation (name, evaluated_at, verdict, status_before,"
                " status_after, detail) VALUES ('momentum', ?, 'bad', 'active', 'watch', ?)",
                (_at(20), PLANTED),
            )
            conn.execute(
                "INSERT INTO strategy_curation (name, evaluated_at, verdict, status_before,"
                " status_after, detail) VALUES ('momentum', ?, 'good', 'watch', 'watch', 'same')",
                (_at(15),),
            )
            conn.execute("INSERT INTO skill_reviews VALUES ('momentum', ?, ?)", (sha, _at(25)))
            conn.execute(
                "INSERT INTO memory_proposals (kind, entry, status, created_at, decided_at)"
                " VALUES ('operator_profile', ?, 'accepted', ?, ?)",
                (PLANTED, _at(31), _at(30)),
            )
            conn.execute(
                "INSERT INTO memory_proposals (kind, entry, status, created_at)"
                " VALUES ('operator_profile', 'pending one', 'pending', ?)",
                (_at(29),),
            )
            conn.execute(
                "INSERT INTO memory_notes VALUES ('agent_notes', ?, ?)",
                (json.dumps(["spreads widen late", PLANTED]), _at(28)),
            )
            conn.execute(
                "INSERT INTO memory_reviews (at, trades, status, detail) VALUES (?, 10, 'done',"
                " '2 notes')",
                (_at(27),),
            )
            _events(conn)
    finally:
        conn.close()


def _events(conn: sqlite3.Connection) -> None:
    sources = [{"id": "rss:1", "channel": "rss", "url": f"https://example.com/n?token={SHORT_SECRET}",
                "title": "ETF inflows hit a record"}]  # fmt: skip
    for eid, minutes, expires in (("e-old", 600, 360), ("e-new", 30, -210)):
        conn.execute(
            "INSERT INTO signal_events VALUES (?, 'momentum', 'sid', 'BTC/USDT', 'spec', 'bullish',"
            " '0.72', '[\"rss:1\"]', ?, 'claude-haiku', '0.0004', ?, ?)",
            (eid, json.dumps(sources), _at(minutes), _at(expires)),
        )
    conn.execute(
        "INSERT INTO signal_event_attempts VALUES ('a1', 'momentum', 'BTC/USDT', 'spec', ?, 'ok')",
        (_at(30),),
    )


LOG_LINES = (
    "2026-11-11 11:58:00,001 INFO taos.scheduler [-] job scan:momentum ok\n"
    f"2026-11-11 11:59:00,002 ERROR taos.oms [-] boom {PLANTED}\n"
    "Traceback (most recent call last):\n"
    f'  File "/opt/taos/src/taos/oms/x.py", line 1, in f\nValueError: {SECRET_KEY}\n'
    "2026-11-11 11:59:30,003 WARNING taos.marketdata.ws [-] feed fell back to rest\n"
)


def write_logs(paths: ProfilePaths) -> None:
    paths.logs.mkdir(exist_ok=True)
    (paths.logs / "taos.log").write_text(LOG_LINES, encoding="utf-8")


def seed_u2(paths: ProfilePaths) -> None:
    seed_api(paths)
    sha = write_skills(paths)
    _trades(paths)
    _state(paths, sha)
    write_logs(paths)
