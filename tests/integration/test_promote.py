"""`taos profile promote` dan `taos report --compare` (F3-2, PRD 9)."""

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import init_profile, profile_paths
from taos.config.schema import TaosConfig, VenueConfig
from taos.domain.types import OrderIntent
from taos.journal import db
from taos.oms.journal import OmsJournal, SignalRecord
from taos.promote import promote, shadow_required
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


# --- B39: Hyperliquid testnet boleh langsung live_micro tanpa riwayat shadow -----------------

HL_CONFIG = """mode: {mode}
base_currency: USDC
equity_allocation: 300
venues:
  hl:
    type: ccxt
    exchange: hyperliquid
    market: perp
    testnet: true
risk:
  allowlist:
    hl: [BTC/USDC:USDC]
"""


def _hl_profile(name: str, mode: str) -> None:
    paths = init_profile(name).paths
    paths.config.write_text(HL_CONFIG.format(mode=mode), encoding="utf-8")


def test_hyperliquid_testnet_shadow_profile_promotes_without_shadow_history() -> None:
    _hl_profile("hlp", "shadow")

    result = promote("hlp", yes=True, now=lambda: NOW)

    assert result.ready, result.criteria
    assert result.applied
    assert "B39" in " ".join(c.detail for c in result.criteria)
    assert "mode: live_micro" in profile_paths("hlp").config.read_text(encoding="utf-8")


def test_hyperliquid_testnet_paper_profile_is_guided_straight_to_live_micro() -> None:
    _hl_profile("hlpaper", "paper")

    result = promote("hlpaper", yes=True, now=lambda: NOW)

    assert result.target == "live_micro"
    assert not result.applied  # live butuh profil baru dengan journal bersih
    assert "mode: live_micro" in result.guidance
    assert "taos init hlpaper-hl" in result.guidance
    assert {c.name for c in result.criteria} == {"days running", "closed trades"}


_HL_VENUE = {"type": "ccxt", "exchange": "hyperliquid", "market": "perp", "testnet": True}
_BINANCE_VENUE = {"type": "ccxt", "exchange": "binance", "testnet": True}


@pytest.mark.parametrize(
    ("venues", "required"),
    [
        ({"hl": _HL_VENUE}, False),
        ({"hl": _HL_VENUE, "paper": {"type": "paper"}}, False),
        ({"hl": _HL_VENUE, "binance": _BINANCE_VENUE}, True),  # venue lain tetap aturan lama
        ({"binance": _BINANCE_VENUE}, True),
        ({"paper": {"type": "paper"}}, True),
    ],
)
def test_shadow_required_only_skipped_for_hyperliquid_testnet(
    venues: dict[str, dict[str, object]], required: bool
) -> None:
    config = TaosConfig.model_validate({"base_currency": "USDC", "venues": venues})

    assert shadow_required(config) is required


def test_hyperliquid_mainnet_is_never_shadow_exempt() -> None:
    # Mainnet ditolak validasi F6L; predikat tetap konservatif bila validasi itu dilonggarkan.
    venue = VenueConfig.model_validate({**_HL_VENUE, "testnet": False})
    config = TaosConfig.model_construct(venues={"hl": venue})

    assert shadow_required(config) is True


def test_binance_shadow_profile_still_needs_shadow_history() -> None:
    _shadow(days=0)

    result = promote("shadowp", yes=True, now=lambda: NOW)

    assert not result.ready
    assert not result.applied
    assert "days in shadow" in {c.name for c in result.criteria if not c.ok}


def test_promote_cli_reports_criteria() -> None:
    _shadow(days=1)
    out = cli.invoke(app, ["profile", "promote", "--profile", "shadowp"])

    assert out.exit_code == 1
    assert "shadow -> live_micro" in out.output
    assert "days in shadow" in out.output
