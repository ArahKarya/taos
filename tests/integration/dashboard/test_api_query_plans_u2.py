"""U2 kinerja di Pi: query feed audit, event, sesi agent, dan detail run memakai indeks (B59).

Sama dengan `test_api_query_plans.py`: `SCAN <tabel tumbuh>` tanpa indeks, atau query luar yang
diurutkan di B-tree sementara, = gagal. Migrasi trades/state 0013 menambah indeks yang dibutuhkan.
"""

import sqlite3

import pytest

from taos.config.profile import init_profile
from taos.dashboard import api_agent, api_audit, api_journal, api_research, audit_scan
from taos.journal import db

GROWING = {
    "trades": {"signals", "order_intents", "risk_decisions", "orders", "fills", "reconciliations",
               "kill_switch_events", "guardian_events"},
    "state": {"signal_events", "signal_event_attempts", "sessions", "messages", "tool_calls",
              "pipeline_runs", "pipeline_tasks", "pipeline_edges"},
}  # fmt: skip
ALIASES = {
    "k": "kill_switch_events", "c": "reconciliations", "p": "reconciliations",
    "i": "order_intents", "r": "risk_decisions", "r2": "risk_decisions", "o": "orders",
    "g": "guardian_events", "n": "pipeline_runs", "h": "sessions", "s": "sessions",
    "m": "messages", "e": "signal_events", "t": "pipeline_tasks", "d": "pipeline_tasks",
}  # fmt: skip
# Tabel kecil (aksi operator / kurator, satu baris per strategi): pindai penuh diterima.
SMALL = {"tx_fee_waiver", "strategy_curation", "strategy_review", "memory_proposal"}


def _bad(conn: sqlite3.Connection, kind: str, sql: str, params: tuple[object, ...]) -> list[str]:
    rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    bad: list[str] = []
    for row in rows:
        parent, line = int(row[1]), str(row[3])
        words = line.split()
        table = ALIASES.get(words[1], words[1]) if len(words) >= 2 else ""
        if words[0] == "SCAN" and table in GROWING[kind] and "USING" not in line:
            bad.append(line)
        if line.startswith("USE TEMP B-TREE FOR ORDER BY") and parent == 0:
            bad.append(line)
    return bad


CURSOR = ("2026-11-11T05:00:00+00:00", "kill_switch", 5)


def _audit_cases() -> list[tuple[str, str, str, tuple[object, ...]]]:
    cases: list[tuple[str, str, str, tuple[object, ...]]] = []
    for source in api_audit.SOURCES:
        if source.kind in SMALL:
            continue
        for label, cursor in (("first", None), ("next", CURSOR)):
            clause, extra = api_audit._bound(source, cursor)  # pyright: ignore[reportPrivateUsage]
            sql = source.sql.format(bound=clause)
            cases.append((f"audit {source.kind} {label}", source.db, sql,
                          (*source.params, *extra, 51)))  # fmt: skip
    return cases


CASES = [
    *_audit_cases(),
    ("risk config first seen", "trades", audit_scan.CONFIG_SQL, ()),
    ("episode last bad", "trades", audit_scan.EPISODE_QUERIES[0], ("paper", "mismatch", "z", 9)),
    ("episode last good", "trades", audit_scan.EPISODE_QUERIES[1], ("paper", "ok", "z")),
    ("episode first bad", "trades", audit_scan.EPISODE_QUERIES[2],
     ("paper", "error", "a", "z", 9)),
    ("episode next venue", "trades", audit_scan.EPISODE_QUERIES[3], ("",)),
    ("decisions by strategy", "trades",
     api_journal.DECISIONS_SQL.format(outcome="1 = 1" + api_journal.STRATEGY_CLAUSE, cursor=""),
     ("momentum", 51)),
    ("events", "state", api_research.EVENTS_SQL.format(filters="1 = 1", cursor=""), (51,)),
    ("events next", "state",
     api_research.EVENTS_SQL.format(filters="1 = 1", cursor=api_research.EVENT_CURSOR),
     ("2026", 1, 51)),
    ("sessions", "state", api_agent.SESSIONS_SQL.format(origin="1 = 1", cursor=""), (51,)),
    ("sessions origin", "state", api_agent.SESSIONS_SQL.format(origin="s.origin = ?", cursor=""),
     ("subagent", 51)),
    ("run tasks", "state", api_research.TASKS_SQL, ("run", 100)),
]  # fmt: skip


@pytest.mark.parametrize(("name", "kind", "sql", "params"), CASES, ids=[c[0] for c in CASES])
def test_u2_queries_use_indexes(name: str, kind: str, sql: str, params: tuple[object, ...]) -> None:
    paths = init_profile("plans").paths
    conn = db.open_database(paths.trades_db if kind == "trades" else paths.state_db, kind)  # pyright: ignore[reportArgumentType]
    try:
        bad = _bad(conn, kind, sql, params)
    finally:
        conn.close()

    assert bad == [], name


def test_without_the_u2_indexes_the_audit_would_scan() -> None:
    """Sabotase: buang indeks migrasi 0013 -> detektor di atas memang menangkap pindai penuh."""
    paths = init_profile("plans").paths
    conn = db.open_database(paths.trades_db, "trades")
    try:
        conn.execute("DROP INDEX idx_guardian_events_at")
        conn.execute("DROP INDEX idx_intents_origin_created")
        guardian = next(s for s in api_audit.SOURCES if s.kind == "guardian")
        order = next(s for s in api_audit.SOURCES if s.kind == "operator_order")
        bad = [*_bad(conn, "trades", guardian.sql.format(bound=""), (51,)),
               *_bad(conn, "trades", order.sql.format(bound=""), (51,))]  # fmt: skip
    finally:
        conn.close()

    assert bad
