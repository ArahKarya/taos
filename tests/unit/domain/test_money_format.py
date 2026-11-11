"""Tampilan IDR (B50): bulat, pemisah ribuan, tanpa notasi eksponen; mata uang lain tak berubah."""

import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from taos.dashboard import fmt
from taos.domain.money_format import amount, grouped, price_for, signed_amount, whole
from taos.gateway.digest import build_digest
from taos.gateway.notices import SOURCES
from taos.journal import db

D = Decimal
FORMAT = {s.name: s.format for s in SOURCES}


def test_idr_amounts_are_whole_with_separators() -> None:
    assert whole(D("10000000.4")) == "10,000,000"
    assert whole(D("-0.4")) == "0"
    assert amount(D("1336844000.50"), "IDR") == "1,336,844,000"
    assert signed_amount(D(1234), "IDR") == "+1,234"
    assert signed_amount(D(-1234), "IDR") == "-1,234"


def test_other_currencies_keep_their_caller_format() -> None:
    assert amount(D("12.345"), "USDT") is None
    assert signed_amount(D(1), "USDC") is None
    assert price_for(D("65000.01"), "BTC/USDT") is None


def test_large_and_tiny_idr_prices_stay_exact() -> None:
    assert grouped(D("1E+3")) == "1,000"
    assert grouped(D("1.335059E+9")) == "1,335,059,000"
    assert grouped(D("0.095952")) == "0.095952"
    assert price_for(D("1335059000"), "BTC/IDR") == "1,335,059,000"
    # 2^63 rupiah tetap utuh: Decimal, bukan float.
    assert grouped(D(9223372036854775807)) == "9,223,372,036,854,775,807"


def test_dashboard_money_per_currency() -> None:
    assert fmt.money(D("10000000.4"), "IDR") == "10,000,000"
    assert fmt.money(D("12.345")) == "12.34"  # format lama untuk USDT
    assert fmt.signed(D("250000"), "IDR") == "+250,000"
    assert fmt.price(D("1335059000"), "BTC/IDR") == "1,335,059,000"
    assert fmt.price(D("65000.10"), "BTC/USDT") == "65000.1"
    assert fmt.price(None, "BTC/IDR") == "-"


def test_fill_and_guardian_notices_group_idr_prices() -> None:
    row = (1, "FILLED", "entry", "indodax", "BTC/IDR", "buy", "0.0005", "0.0005", "1336482000")
    filled = FORMAT["order_events"](row)
    guardian = FORMAT["guardian_events"]((1, "executed", "1300000000", "BTC/IDR", "indodax"))
    usdt = FORMAT["order_events"]((1, "FILLED", "entry", "binance", "BTC/USDT", "buy", "1",
                                   "1", "65000.10"))  # fmt: skip

    assert filled is not None
    assert "@ 1,336,482,000" in filled.text
    assert guardian is not None
    assert "at 1,300,000,000" in guardian.text
    assert usdt is not None
    assert "@ 65000.10" in usdt.text


def _digest(tmp_path: Path, currency: str) -> str:
    conn: sqlite3.Connection = db.open_database(tmp_path / f"{currency}.db", "trades")
    try:
        for i, equity in enumerate(("100000000", "100250000.75")):
            at = datetime(2026, 11, 11, 1 + i, tzinfo=UTC).isoformat()
            conn.execute(
                "INSERT INTO pnl_snapshots (id, profile, equity, realized, unrealized, llm_cost,"
                " at) VALUES (?, 'p', ?, '0', '0', '0', ?)",
                (f"s{i}", equity, at),
            )
        conn.commit()
        return build_digest(conn, date(2026, 11, 11), currency=currency)
    finally:
        conn.close()


def test_digest_shows_idr_equity_whole_with_separators(tmp_path: Path) -> None:
    text = _digest(tmp_path, "IDR")

    assert "Equity: 100,000,000 → 100,250,001 IDR (+250,001)" in text
    assert "realized 0 IDR" in text


def test_digest_keeps_the_usdt_format(tmp_path: Path) -> None:
    assert "Equity: 100000000 → 100250000.75 USDT (+250000.75)" in _digest(tmp_path, "USDT")
