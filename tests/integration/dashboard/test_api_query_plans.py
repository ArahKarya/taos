"""U1 kinerja di Pi: query daftar API tidak memindai penuh tabel yang tumbuh (EXPLAIN QUERY PLAN).

Tabel yang tumbuh tanpa batas: signals, order_intents, risk_decisions, orders, fills, trades,
pnl_snapshots, llm_costs, reconciliations. `SCAN <tabel>` tanpa indeks pada tabel itu = gagal.
"""

import sqlite3

import pytest

from taos.config.profile import init_profile
from taos.dashboard import api_journal, api_trades
from taos.journal import db

GROWING = (
    "signals",
    "order_intents",
    "risk_decisions",
    "orders",
    "fills",
    "trades",
    "pnl_snapshots",
    "llm_costs",
    "reconciliations",
    "kill_switch_events",
)


def _plan(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> list[tuple[int, str]]:
    """(parent, detail): parent 0 = query luar, selain itu subquery."""
    rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    return [(int(r[1]), str(r[3])) for r in rows]


# Alias di SQL API -> tabel; EXPLAIN menampilkan alias.
ALIASES = {
    "o": "orders",
    "f": "fills",
    "s": "signals",
    "r": "risk_decisions",
    "r2": "risk_decisions",
    "i": "order_intents",
    "i2": "order_intents",
    "k": "kill_switch_events",
    "t": "trades",
}


def _full_scans(plan: list[tuple[int, str]], *, allow_sort: bool = False) -> list[str]:
    """Pindai penuh = `SCAN <tabel tumbuh>` tanpa indeks, atau query luar yang diurutkan di B-tree
    sementara (indeks tidak sesuai ORDER BY, jadi LIMIT tidak bisa berhenti lebih awal). Urutan di
    dalam subquery berkorelasi hanya atas baris satu kunci (mis. intent satu sinyal): boleh."""
    bad: list[str] = []
    for parent, line in plan:
        words = line.split()
        table = ALIASES.get(words[1], words[1]) if len(words) >= 2 else ""
        if words[0] == "SCAN" and table in GROWING and "USING" not in line:
            bad.append(line)
        outer = parent == 0
        if line.startswith("USE TEMP B-TREE FOR ORDER BY") and outer and not allow_sort:
            bad.append(line)
    return bad


# Order terbuka disaring lewat idx_orders_status lalu diurutkan: himpunannya kecil (order aktif).
SMALL_SORT = {"orders open"}
CASES = [
    ("orders open", api_journal.ORDERS_SQL.format(state=api_journal.OPEN_CLAUSE, cursor=""), (1,)),
    ("orders all", api_journal.ORDERS_SQL.format(state="1 = 1", cursor=""), (1,)),
    ("fills", api_journal.FILLS_SQL.format(symbol="1 = 1", cursor=""), (1,)),
    ("fills symbol", api_journal.FILLS_SQL.format(symbol="i.symbol = ?", cursor=""), ("X", 1)),
    ("signals", api_journal.SIGNALS_SQL.format(strategy="1 = 1", cursor=""), (1,)),
    ("decisions", api_journal.DECISIONS_SQL.format(outcome="1 = 1", cursor=""), (1,)),
    ("trades closed", api_trades.trades_sql("closed", cursor=False), (1,)),
    ("trades all", api_trades.trades_sql("all", cursor=False), (1,)),
    ("trade legs", api_trades.LEGS_SQL.format(marks="?"), ("t",)),
    ("kill switch", api_journal.KILL_SQL.format(cursor=""), (1,)),
    (
        "trades symbol+strategy",
        api_trades.trades_sql("closed", cursor=False, symbol=True, strategy=True),
        ("X", "s", 1),
    ),
]


@pytest.mark.parametrize(("name", "sql", "params"), CASES, ids=[c[0] for c in CASES])
def test_list_queries_use_indexes(name: str, sql: str, params: tuple[object, ...]) -> None:
    paths = init_profile("plans").paths
    conn = db.open_database(paths.trades_db, "trades")
    try:
        plan = _plan(conn, sql, params)
    finally:
        conn.close()

    assert _full_scans(plan, allow_sort=name in SMALL_SORT) == [], f"{name}: {plan}"
