"""`taos profile promote` dan `taos report --compare` (F3-2, PRD 9)."""

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import init_profile, profile_paths
from taos.domain.types import OrderIntent
from taos.journal import db
from taos.oms.journal import OmsJournal, SignalRecord
from taos.promote import promote
from taos.risk.engine import RiskDecision

D = Decimal
NOW = datetime(2026, 11, 20, tzinfo=UTC)
CANDLE = "2026-11-18T04:00:00+00:00"
SHADOW_CONFIG = """# profil shadow untuk uji
mode: shadow  # mode sekarang
equity_allocation: 300
venues:
  binance:
    type: ccxt
    exchange: binance
    testnet: true
risk:
  allowlist:
    binance: [BTC/USDT]
"""
cli = CliRunner()


def _journal(name: str) -> sqlite3.Connection:
    return db.open_database(profile_paths(name).trades_db, "trades")


def _signal(name: str, venue: str, decision: str | None, *, candle: str = CANDLE) -> None:
    conn = _journal(name)
    journal = OmsJournal(conn, clock=lambda: NOW - timedelta(days=2))
    sid = journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
    key = f"ema-trend-4h:{venue}:BTC/USDT:4h:{candle}"
    signal = journal.record_signal(SignalRecord(sid, "BTC/USDT", venue, "long", key))
    if decision is not None and signal is not None:
        intent = OrderIntent(venue=venue, symbol="BTC/USDT", side="buy", type="market",
                             qty=D("0.01"), attached_stop_loss=D(90), signal_id=signal,
                             strategy_id=sid, created_at=NOW - timedelta(days=2))  # fmt: skip
        approved = decision == "approved"
        risk = RiskDecision(approved, "opening", None if approved else "R8",
                            None if approved else "policy", (), "hash")  # fmt: skip
        with journal.transaction() as tx:
            journal.record_intent(tx, intent)
            journal.record_decision(tx, intent.intent_id, risk)
    conn.close()


def _shadow(*, days: int = 8, mismatch: bool = False) -> None:
    paths = init_profile("shadowp").paths
    paths.config.write_text(SHADOW_CONFIG, encoding="utf-8")
    conn = _journal("shadowp")
    started = (NOW - timedelta(days=days)).isoformat()
    conn.execute("INSERT INTO external_baselines (venue, recorded_at) VALUES ('binance', ?)",
                 (started,))  # fmt: skip
    status = "mismatch" if mismatch else "ok"
    conn.execute(
        "INSERT INTO reconciliations (id, venue, status, at) VALUES ('r1', 'binance', ?, ?)",
        (status, (NOW - timedelta(days=1)).isoformat()),
    )
    conn.close()


def _paper() -> None:
    init_profile("paperp")


def test_paper_profile_is_guided_to_a_separate_shadow_profile() -> None:
    _paper()
    result = promote("paperp", yes=True, now=lambda: NOW)

    assert result.current == "paper"
    assert result.target == "shadow"
    assert not result.applied
    assert "taos init paperp-shadow" in result.guidance
    assert {c.name for c in result.criteria} == {"days running", "closed trades"}


def test_shadow_with_all_criteria_switches_to_live_micro_keeping_comments() -> None:
    _shadow()
    _paper()
    _signal("shadowp", "binance", "approved")
    _signal("paperp", "paper", "approved")

    result = promote("shadowp", paper_profile="paperp", yes=True, now=lambda: NOW)

    assert result.ready, result.criteria
    assert result.applied
    text = profile_paths("shadowp").config.read_text(encoding="utf-8")
    assert "mode: live_micro" in text
    assert "# profil shadow untuk uji" in text


def test_shadow_with_a_mismatch_or_too_few_days_is_not_promoted() -> None:
    _shadow(days=3, mismatch=True)
    _paper()

    result = promote("shadowp", paper_profile="paperp", yes=True, now=lambda: NOW)

    assert not result.ready
    assert not result.applied
    failed = {c.name for c in result.criteria if not c.ok}
    assert {"days in shadow", "clean reconciliation"} <= failed
    assert "mode: shadow" in profile_paths("shadowp").config.read_text(encoding="utf-8")


def test_live_micro_cannot_go_to_full_live_yet() -> None:
    _shadow()
    profile_paths("shadowp").config.write_text(
        SHADOW_CONFIG.replace("mode: shadow", "mode: live_micro"), encoding="utf-8"
    )
    result = promote("shadowp", yes=True, now=lambda: NOW)

    assert result.target is None
    assert "T3" in result.guidance


def test_report_compare_lists_disagreements() -> None:
    _shadow()
    _paper()
    _signal("shadowp", "binance", "rejected")
    _signal("paperp", "paper", "approved")
    _signal("paperp", "paper", None, candle="2026-11-18T08:00:00+00:00")

    out = cli.invoke(app, ["report", "--profile", "shadowp", "--compare", "paperp",
                           "--since", "2026-11-01"])  # fmt: skip

    assert out.exit_code == 0, out.output
    assert "0/1 shared signals agree" in out.output
    assert "only in paperp: 1" in out.output
    assert "rejected R8" in out.output


def test_promote_cli_reports_criteria() -> None:
    _shadow(days=1)
    out = cli.invoke(app, ["profile", "promote", "--profile", "shadowp"])

    assert out.exit_code == 1
    assert "shadow -> live_micro" in out.output
    assert "days in shadow" in out.output
