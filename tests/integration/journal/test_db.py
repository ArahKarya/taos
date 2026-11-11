import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.journal import db
from taos.journal.decimal_codec import from_db, to_db

NOW = "2026-11-03T00:00:00Z"


@pytest.fixture
def trades(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = db.open_database(tmp_path / "trades.db", "trades")
    yield conn
    conn.close()


@pytest.fixture
def state(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = db.open_database(tmp_path / "state.db", "state")
    yield conn
    conn.close()


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows}


def _insert_strategy(conn: sqlite3.Connection, strategy_id: str = "s1") -> None:
    conn.execute(
        "INSERT INTO strategies (id, name, version, status, pinned, created_by, created_at)"
        " VALUES (?, 'breakout', '1', 'draft', 0, 'operator', ?)",
        (strategy_id, NOW),
    )


def _insert_intent(conn: sqlite3.Connection, intent_id: str = "i1", rationale: str = "") -> None:
    conn.execute(
        "INSERT INTO order_intents (id, strategy_id, venue, symbol, side, type, qty,"
        " reduce_only, origin, rationale, session_id, message_id, created_at)"
        " VALUES (?, 's1', 'paper', 'BTC/USDT', 'buy', 'market', ?, 0, 'agent', ?,"
        " 'sess', 'm1', ?)",
        (intent_id, to_db(Decimal("0.001")), rationale, NOW),
    )


def _insert_order(conn: sqlite3.Connection, order_id: str, client_order_id: str) -> None:
    conn.execute(
        "INSERT INTO orders (id, intent_id, role, client_order_id, status, qty, filled_qty,"
        " net_qty, created_at, updated_at)"
        " VALUES (?, 'i1', 'entry', ?, 'PROPOSED', '1', '0', '0', ?, ?)",
        (order_id, client_order_id, NOW, NOW),
    )


# --- koneksi -------------------------------------------------------------------------------


def test_connection_pragmas(trades: sqlite3.Connection) -> None:
    assert trades.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert trades.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert trades.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_unknown_database_kind_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown database"):
        db.open_database(tmp_path / "x.db", "nope")  # pyright: ignore[reportArgumentType]


# --- migrasi -------------------------------------------------------------------------------


def test_trades_schema_has_all_tables(trades: sqlite3.Connection) -> None:
    expected = {
        "schema_version",
        "strategies",
        "signals",
        "order_intents",
        "risk_decisions",
        "orders",
        "order_events",
        "fills",
        "positions",
        "pnl_snapshots",
        "kill_switch_events",
        "guardian_events",
        "reconciliations",
        "llm_costs",
        "trades_fts",
    }
    assert expected <= _tables(trades)


def test_state_schema_has_all_tables(state: sqlite3.Connection) -> None:
    assert {"schema_version", "sessions", "messages", "model_usage", "messages_fts"} <= _tables(
        state
    )


@pytest.mark.parametrize("kind", ["trades", "state"])
def test_migrations_are_idempotent(tmp_path: Path, kind: db.DatabaseKind) -> None:
    path = tmp_path / f"{kind}.db"
    db.open_database(path, kind).close()
    conn = sqlite3.connect(path)
    schema_before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    versions_before = conn.execute("SELECT * FROM schema_version").fetchall()
    conn.close()

    conn = db.open_database(path, kind)
    applied = db.migrate(conn, kind)
    schema_after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    versions_after = conn.execute("SELECT * FROM schema_version").fetchall()
    conn.close()

    assert applied == []
    assert schema_after == schema_before
    assert versions_after == versions_before


@pytest.mark.parametrize("kind", ["trades", "state"])
def test_migration_status_is_current_after_open(tmp_path: Path, kind: db.DatabaseKind) -> None:
    conn = db.open_database(tmp_path / f"{kind}.db", kind)

    status = db.migration_status(conn, kind)
    conn.close()

    assert status.current == status.latest
    assert status.latest >= 1
    assert status.is_current


def test_migration_status_of_empty_database(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "empty.db")

    status = db.migration_status(conn, "trades")
    conn.close()

    assert status.current == 0
    assert not status.is_current


def test_failed_migration_is_rolled_back(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.db")
    broken = [
        db.Migration(1, "ok", "CREATE TABLE a (x INTEGER);"),
        db.Migration(2, "broken", "CREATE TABLE b (y INTEGER); INSERT INTO nope VALUES (1);"),
    ]

    with pytest.raises(sqlite3.OperationalError):
        db.apply_migrations(conn, broken)

    tables = _tables(conn)
    versions = [row[0] for row in conn.execute("SELECT version FROM schema_version")]
    conn.close()
    assert "a" in tables
    assert "b" not in tables
    assert versions == [1]


def test_migration_files_are_numbered_without_gaps() -> None:
    for kind in ("trades", "state"):
        versions = [m.version for m in db.load_migrations(kind)]
        assert versions == list(range(1, len(versions) + 1))


def test_duplicate_migration_version_is_refused(tmp_path: Path) -> None:
    """Dua file bernomor sama: `apply_one` akan menganggap yang kedua "kalah balapan" dan
    melewatinya diam-diam. Harus gagal keras saat dimuat (review B15, H1)."""
    (tmp_path / "0001_first.sql").write_text("CREATE TABLE a (x INTEGER);", encoding="utf-8")
    (tmp_path / "0002_left.sql").write_text("CREATE TABLE b (x INTEGER);", encoding="utf-8")
    (tmp_path / "0002_right.sql").write_text("CREATE TABLE c (x INTEGER);", encoding="utf-8")

    with pytest.raises(db.DuplicateMigrationError, match=r"0002.*left.*right"):
        db.load_migrations("trades", folder=tmp_path)


def test_migrations_load_from_an_explicit_folder(tmp_path: Path) -> None:
    (tmp_path / "0001_first.sql").write_text("CREATE TABLE a (x INTEGER);", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")

    assert [(m.version, m.name) for m in db.load_migrations("trades", folder=tmp_path)] == [
        (1, "first")
    ]


def test_v9_trades_db_upgrades_to_risk_state(tmp_path: Path) -> None:
    """Journal yang sudah di versi 9 (solana_finality) naik ke 10 dan mendapat `risk_state`."""
    path = tmp_path / "trades.db"
    conn = db.connect(path)
    old = [m for m in db.load_migrations("trades") if m.version <= 9]
    db.apply_migrations(conn, old)
    assert db.current_version(conn) == 9
    assert "risk_state" not in _tables(conn)
    conn.close()

    conn = db.open_database(path, "trades")
    names = dict(conn.execute("SELECT version, name FROM schema_version").fetchall())
    tables = _tables(conn)
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    conn.close()

    assert names[9] == "solana_finality"
    assert names[10] == "risk_state"
    assert "risk_state" in tables
    assert "idx_reconciliations_venue_at" in indexes


# --- constraint ----------------------------------------------------------------------------


def test_client_order_id_is_unique(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)
    _insert_order(trades, "o1", "coid-1")

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert_order(trades, "o2", "coid-1")


def test_venue_fill_id_is_unique_per_venue(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)
    _insert_order(trades, "o1", "coid-1")
    insert = (
        "INSERT INTO fills (id, order_id, venue, venue_fill_id, qty, price, fee, fee_asset, at)"
        " VALUES (?, 'o1', ?, 'f-1', '1', '100', '0.1', 'USDT', ?)"
    )
    trades.execute(insert, ("fill-a", "binance", NOW))
    trades.execute(insert, ("fill-b", "paper", NOW))

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        trades.execute(insert, ("fill-c", "binance", NOW))


@pytest.mark.parametrize(
    ("column", "bad_value"),
    [("side", "hold"), ("type", "iceberg"), ("origin", "llm"), ("reduce_only", 2)],
)
def test_intent_enums_are_checked(
    trades: sqlite3.Connection, column: str, bad_value: object
) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(f"UPDATE order_intents SET {column} = ? WHERE id = 'i1'", (bad_value,))  # noqa: S608


def test_order_status_is_checked(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)
    _insert_order(trades, "o1", "coid-1")

    trades.execute("UPDATE orders SET status = 'PARTIALLY_FILLED' WHERE id = 'o1'")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute("UPDATE orders SET status = 'DONE' WHERE id = 'o1'")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO strategies (id, name, version, status, pinned, created_by, created_at)"
        " VALUES ('x', 'n', '1', 'live', 0, 'operator', '2026')",
        "INSERT INTO kill_switch_events (id, scope, mode, action, trigger, actor, at)"
        " VALUES ('k', 'planet', 'kill', 'on', 'operator', 'me', '2026')",
        "INSERT INTO risk_decisions (id, intent_id, decision, failure_category, details_json,"
        " config_hash, decided_at) VALUES ('r', 'i1', 'rejected', 'vibes', '{}', 'h', '2026')",
        "INSERT INTO llm_costs (id, session_id, model, task, input_tokens, output_tokens,"
        " cost_usd, at) VALUES ('c', 's', 'm', 't', -1, 0, '0', '2026')",
    ],
)
def test_other_enums_and_ranges_are_checked(trades: sqlite3.Connection, sql: str) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(sql)


def test_foreign_keys_are_enforced(trades: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        _insert_order(trades, "o1", "coid-1")


def test_money_columns_reject_non_text(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(
            "INSERT INTO order_intents (id, strategy_id, venue, symbol, side, type, qty,"
            " reduce_only, origin, rationale, session_id, message_id, created_at)"
            " VALUES ('i9', 's1', 'paper', 'BTC/USDT', 'buy', 'market', 0.001, 0, 'agent',"
            " '', 's', 'm', ?)",
            (NOW,),
        )


def test_decimal_survives_database_round_trip(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)
    trades.execute(
        "UPDATE order_intents SET qty = ?, limit_price = ? WHERE id = 'i1'",
        (to_db(Decimal("0.00000001")), to_db(Decimal("123456789.123456789"))),
    )

    qty, price = trades.execute(
        "SELECT qty, limit_price FROM order_intents WHERE id = 'i1'"
    ).fetchone()

    assert from_db(qty) == Decimal("0.00000001")
    assert from_db(price) == Decimal("123456789.123456789")


# --- FTS -----------------------------------------------------------------------------------


def test_trades_fts_is_filled_by_triggers(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)
    trades.execute(
        "INSERT INTO signals (id, strategy_id, symbol, venue, direction, strength, rationale,"
        " source, session_id, message_id, idempotency_key, created_at)"
        " VALUES ('g1', 's1', 'BTC/USDT', 'paper', 'long', '0.8', 'breakout volume tinggi',"
        " 'scan', 'sess', 'm1', 'k1', ?)",
        (NOW,),
    )
    _insert_intent(trades, rationale="masuk setelah retest support")

    def search(term: str) -> list[tuple[str, str]]:
        return trades.execute(
            "SELECT source, source_id FROM trades_fts WHERE trades_fts MATCH ? ORDER BY source",
            (term,),
        ).fetchall()

    assert search("breakout") == [("signals", "g1")]
    assert search("retest") == [("order_intents", "i1")]

    trades.execute("UPDATE order_intents SET rationale = 'batal' WHERE id = 'i1'")
    assert search("retest") == []
    assert search("batal") == [("order_intents", "i1")]

    trades.execute("DELETE FROM signals WHERE id = 'g1'")
    assert search("breakout") == []


def test_messages_fts_is_filled_by_triggers(state: sqlite3.Connection) -> None:
    state.execute(
        "INSERT INTO sessions (id, model, started_at) VALUES ('sess', 'claude-sonnet-5-5', ?)",
        (NOW,),
    )
    state.execute(
        "INSERT INTO messages (id, session_id, role, content, created_at)"
        " VALUES ('m1', 'sess', 'user', 'tolong cek posisi ETH', ?)",
        (NOW,),
    )

    def search(term: str) -> list[str]:
        rows = state.execute(
            "SELECT message_id FROM messages_fts WHERE messages_fts MATCH ?", (term,)
        ).fetchall()
        return [row[0] for row in rows]

    assert search("posisi") == ["m1"]

    state.execute("UPDATE messages SET content = 'lupakan' WHERE id = 'm1'")
    assert search("posisi") == []
    assert search("lupakan") == ["m1"]

    state.execute("DELETE FROM messages WHERE id = 'm1'")
    assert search("lupakan") == []


def test_message_role_is_checked(state: sqlite3.Connection) -> None:
    state.execute("INSERT INTO sessions (id, model, started_at) VALUES ('s', 'm', ?)", (NOW,))

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        state.execute(
            "INSERT INTO messages (id, session_id, role, content, created_at)"
            " VALUES ('m', 's', 'robot', 'x', ?)",
            (NOW,),
        )


def test_rejected_decision_must_name_failed_check(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)
    insert = (
        "INSERT INTO risk_decisions (id, intent_id, decision, failed_check, failure_category,"
        " details_json, config_hash, decided_at) VALUES (?, 'i1', ?, ?, ?, '{}', 'h', ?)"
    )
    trades.execute(insert, ("r1", "rejected", "R3", "policy", NOW))
    trades.execute(insert, ("r2", "approved", None, None, NOW))

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(insert, ("r3", "rejected", None, None, NOW))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(insert, ("r4", "approved", "R3", None, NOW))


def test_venue_kill_switch_requires_venue(trades: sqlite3.Connection) -> None:
    insert = (
        "INSERT INTO kill_switch_events (id, scope, venue, mode, action, trigger, actor, at)"
        " VALUES (?, ?, ?, 'kill', 'on', 'operator', 'op', ?)"
    )
    trades.execute(insert, ("k1", "global", None, NOW))
    trades.execute(insert, ("k2", "venue", "binance", NOW))

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(insert, ("k3", "venue", None, NOW))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(insert, ("k4", "global", "binance", NOW))


# --- perbaikan review ----------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", "abc", "NaN", "1.2.3", "1-2", "--1", "1e5", " 1", "+1"])
def test_money_columns_reject_non_decimal_text(trades: sqlite3.Connection, bad: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(
            "INSERT INTO pnl_snapshots (id, profile, equity, realized, unrealized, llm_cost, at)"
            " VALUES ('p', 'demo', ?, '0', '0', '0', ?)",
            (bad, NOW),
        )


def test_money_columns_accept_signed_decimal_text(trades: sqlite3.Connection) -> None:
    trades.execute(
        "INSERT INTO pnl_snapshots (id, profile, equity, realized, unrealized, llm_cost, at)"
        " VALUES ('p', 'demo', '300', '-12.5', '0.00000001', '.5', ?)",
        (NOW,),
    )


@pytest.mark.parametrize("qty", ["0", "-1", "0.0"])
def test_order_and_fill_quantities_must_be_positive(trades: sqlite3.Connection, qty: str) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)
    _insert_order(trades, "o1", "coid-1")

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute("UPDATE orders SET qty = ? WHERE id = 'o1'", (qty,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute("UPDATE order_intents SET qty = ? WHERE id = 'i1'", (qty,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(
            "INSERT INTO fills (id, order_id, venue, venue_fill_id, qty, price, fee, fee_asset, at)"
            " VALUES ('f', 'o1', 'paper', 'v1', ?, '100', '0', 'USDT', ?)",
            (qty, NOW),
        )


def test_order_event_statuses_are_checked(trades: sqlite3.Connection) -> None:
    _insert_strategy(trades)
    _insert_intent(trades)
    _insert_order(trades, "o1", "coid-1")
    insert = (
        "INSERT INTO order_events (id, order_id, from_status, to_status, at)"
        " VALUES (?, 'o1', ?, ?, ?)"
    )
    trades.execute(insert, ("e1", None, "PROPOSED", NOW))

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(insert, ("e2", "PROPOSED", "DONE", NOW))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        trades.execute(insert, ("e3", "WAITING", "SUBMITTED", NOW))


def test_migration_applied_by_another_process_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "trades.db"
    first = db.connect(path)
    second = db.connect(path)
    migration = db.load_migrations("trades")[0]
    db.apply_migrations(first, [migration])

    # `second` sudah membaca versi 0 sebelum `first` selesai: tidak boleh gagal.
    applied = db.apply_one(second, migration)

    assert applied is False
    assert db.current_version(second) == 1
    first.close()
    second.close()


def test_database_newer_than_code_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "trades.db"
    db.open_database(path, "trades").close()
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO schema_version VALUES (999, 'future', ?)", (NOW,))
    conn.commit()
    conn.close()

    with pytest.raises(db.SchemaTooNewError, match="999"):
        db.open_database(path, "trades")


def test_risk_state_migration_tolerates_an_existing_table(tmp_path: Path) -> None:
    """0010 memakai IF NOT EXISTS: journal yang sudah punya tabel itu tetap bisa naik versi."""
    path = tmp_path / "trades.db"
    conn = db.connect(path)
    db.apply_migrations(conn, [m for m in db.load_migrations("trades") if m.version < 10])
    conn.execute(
        "CREATE TABLE risk_state (scope TEXT NOT NULL, key TEXT NOT NULL, value_json TEXT NOT"
        " NULL, updated_at TEXT NOT NULL, PRIMARY KEY (scope, key)) STRICT"
    )
    conn.close()

    conn = db.open_database(path, "trades")
    version = db.current_version(conn)
    latest = db.migration_status(conn, "trades").latest
    conn.close()

    assert version == latest >= 10
