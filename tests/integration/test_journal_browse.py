"""`taos journal search|export` (FR-JRN-04, FR-CLI-01): hanya baca, Decimal sebagai teks, waktu
ISO UTC, urutan kolom stabil, tanpa rahasia."""

import csv
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from typer.testing import CliRunner

from taos.browse.kinds import KINDS
from taos.browse.query import BrowseError, JournalQuery, open_journal, search
from taos.cli import app
from taos.config.profile import profile_paths
from taos.journal import db
from taos.oms.journal import OmsJournal, SignalRecord
from tests.integration.test_report import _journal

cli = CliRunner()
SECRET = "sEcReT-binance-value-77"  # < 32 karakter: hanya redaksi rahasia terdaftar yang menangkap
EARLY = "2026-01-01"


def _seed() -> None:
    _journal()
    paths = profile_paths("demo")
    paths.env.write_text(f"BINANCE_API_SECRET={SECRET}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    conn = db.open_database(paths.trades_db, "trades")
    journal = OmsJournal(conn)
    sid = journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
    for symbol, rationale in (("BTC/USDT", f"breakout; key {SECRET} leaked"),
                              ("ETH/USDT", "ema cross confirmed")):  # fmt: skip
        key = f"ema-trend-4h:paper:{symbol}:4h:c"
        strength = Decimal("0.00000100")
        journal.record_signal(SignalRecord(sid, symbol, "paper", "long", key, rationale, strength))
    conn.execute(
        "INSERT INTO kill_switch_events (id, scope, venue, mode, action, trigger, actor, at)"
        " VALUES ('k1', 'global', NULL, 'kill', 'on', 'operator', 'cli', ?)",
        (datetime.now(UTC).isoformat(),),
    )
    conn.close()
    state = db.open_database(paths.state_db, "state")
    state.execute(
        "INSERT INTO memory_notes (kind, entries, updated_at) VALUES ('agent_notes', ?, ?)",
        (json.dumps(["BTC likes Mondays", "avoid thin books"]), datetime.now(UTC).isoformat()),
    )
    state.close()


def _query(kind: str, **kw: object) -> JournalQuery:
    return JournalQuery(profile="demo", kind=kind, **kw)  # type: ignore[arg-type]


def test_every_kind_is_searchable_with_its_stable_columns() -> None:
    _seed()
    for kind, spec in KINDS.items():
        result = search(_query(kind))
        assert result.columns == spec.columns
        assert result.rows, kind


def test_decimals_are_plain_strings_and_times_iso_utc() -> None:
    _seed()

    fills = search(_query("fills"))

    cols = fills.columns
    for row in fills.rows:
        record = dict(zip(cols, row, strict=True))
        assert "E" not in record["price"]
        assert "e" not in record["fee"]
        assert record["price"].replace(".", "").isdigit()
        assert datetime.fromisoformat(record["at"]).utcoffset() == timedelta(0)
        assert record["at"].endswith("+00:00")
    signals = search(_query("signals"))
    strengths = {r[signals.columns.index("strength")] for r in signals.rows}
    assert strengths == {"0.00000100"}  # teks journal apa adanya, bukan float/eksponen


def test_filters_symbol_strategy_text_period_and_limit() -> None:
    _seed()

    eth = search(_query("signals", symbol="ETH/USDT"))
    assert [r[eth.columns.index("symbol")] for r in eth.rows] == ["ETH/USDT"]
    assert len(search(_query("signals", text="CROSS")).rows) == 1
    assert len(search(_query("signals", strategy="ema-trend-4h")).rows) == 2
    assert search(_query("signals", strategy="other")).rows == ()
    future = datetime.now(UTC) + timedelta(days=1)
    assert search(_query("orders", since=future)).rows == ()
    assert search(_query("orders", until=datetime(2026, 1, 2, tzinfo=UTC))).rows == ()
    assert len(search(_query("orders", limit=1)).rows) == 1


def test_symbol_filter_on_a_kind_without_symbols_is_rejected() -> None:
    _seed()

    with pytest.raises(BrowseError, match="kill"):
        search(_query("kill", symbol="BTC/USDT"))


def test_secrets_are_redacted_and_ids_stay_usable() -> None:
    _seed()

    signals = search(_query("signals"))

    text = json.dumps(signals.rows)
    assert SECRET not in text
    assert "***" in text
    ids = [r[0] for r in signals.rows]
    assert all(len(i) == 36 and i.count("-") == 4 for i in ids)  # uuid hex, bukan '***'


def test_connections_are_read_only() -> None:
    _seed()

    with (
        open_journal(profile_paths("demo").trades_db, "trades") as conn,
        pytest.raises(sqlite3.OperationalError, match=r"readonly|read-only"),
    ):
        conn.execute("DELETE FROM signals")


def test_search_works_while_the_daemon_holds_a_write_transaction() -> None:
    _seed()
    writer = db.connect(profile_paths("demo").trades_db)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("DELETE FROM kill_switch_events")
    try:
        result = search(_query("kill"))
    finally:
        writer.execute("ROLLBACK")
        writer.close()

    assert len(result.rows) == 1  # pembaca WAL melihat data yang sudah di-commit


def test_journal_files_are_unchanged_by_search_and_export(tmp_path: Path) -> None:
    _seed()
    paths = profile_paths("demo")
    before = {p.name: p.read_bytes() for p in paths.root.glob("*.db")}

    for kind in KINDS:
        search(_query(kind))
    out = cli.invoke(app, ["journal", "export", "-p", "demo", "--kind", "orders",
                           "--from", EARLY, "--out", str(tmp_path / "o.csv")])  # fmt: skip
    assert out.exit_code == 0, out.output

    assert {p.name: p.read_bytes() for p in paths.root.glob("*.db")} == before


def test_export_csv_has_header_and_no_secret(tmp_path: Path) -> None:
    _seed()
    target = tmp_path / "signals.csv"

    args = ["--from", EARLY, "--to", "2100-01-01", "--out", str(target)]
    out = cli.invoke(app, ["journal", "export", "-p", "demo", "--kind", "signals", *args])

    assert out.exit_code == 0, out.output
    raw = target.read_text(encoding="utf-8")
    assert SECRET not in raw
    rows = list(csv.reader(raw.splitlines()))
    assert tuple(rows[0]) == KINDS["signals"].columns
    assert len(rows) == 3
    assert oct(target.stat().st_mode & 0o777) == oct(0o600)


def test_export_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    _seed()
    target = tmp_path / "f.csv"
    target.write_text("keep", encoding="utf-8")
    args = ["journal", "export", "-p", "demo", "--kind", "fills", "--from", EARLY,
            "--out", str(target)]  # fmt: skip

    assert cli.invoke(app, args).exit_code == 1
    assert target.read_text(encoding="utf-8") == "keep"
    assert cli.invoke(app, [*args, "--force"]).exit_code == 0
    assert target.read_text(encoding="utf-8").startswith("id,")


def test_export_parquet_keeps_decimals_as_text(tmp_path: Path) -> None:
    _seed()
    target = tmp_path / "fills.parquet"

    out = cli.invoke(app, ["journal", "export", "-p", "demo", "--kind", "fills",
                           "--from", EARLY, "--out", str(target)])  # fmt: skip

    assert out.exit_code == 0, out.output
    con = duckdb.connect()
    try:
        relation = con.sql("SELECT * FROM read_parquet($path)", params={"path": str(target)})
        assert tuple(relation.columns) == KINDS["fills"].columns
        assert {str(t) for t in relation.types} == {"VARCHAR"}
        rows = relation.fetchall()
    finally:
        con.close()
    assert rows == list(search(_query("fills")).rows)


def test_search_cli_prints_rows_and_json() -> None:
    _seed()

    out = cli.invoke(app, ["journal", "search", "-p", "demo", "--kind", "notes",
                           "--text", "mondays"])  # fmt: skip
    assert out.exit_code == 0, out.output
    assert "BTC likes Mondays" in out.output
    assert "avoid thin books" not in out.output

    out = cli.invoke(app, ["journal", "search", "-p", "demo", "--kind", "trades", "--json"])
    assert out.exit_code == 0, out.output
    assert len(json.loads(out.output)) == 2


def test_unknown_profile_and_bad_dates_are_clear_errors() -> None:
    out = cli.invoke(app, ["journal", "search", "-p", "ghost", "--kind", "orders"])
    assert out.exit_code == 1
    assert "not found" in out.output

    _seed()
    out = cli.invoke(app, ["journal", "search", "-p", "demo", "--kind", "orders",
                           "--from", "yesterday"])  # fmt: skip
    assert out.exit_code == 1
    assert "--from" in out.output


def test_bad_env_permissions_fail_closed(tmp_path: Path) -> None:
    _seed()
    profile_paths("demo").env.chmod(0o644)

    out = cli.invoke(app, ["journal", "export", "-p", "demo", "--kind", "signals",
                           "--from", EARLY, "--out", str(tmp_path / "s.csv")])  # fmt: skip

    assert out.exit_code == 1
    assert "chmod 600" in out.output
    assert not (tmp_path / "s.csv").exists()
