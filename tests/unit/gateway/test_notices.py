"""Format notice FR-GW-05 per jenis event journal (#70)."""

from taos.gateway.health import ReconciliationWatch
from taos.gateway.notices import SOURCES, Notice, dicts, wanted

FORMAT = {s.name: s.format for s in SOURCES}


def _order(status: str, role: str = "entry") -> Notice | None:
    row = (1, status, role, "binance", "BTC/USDT", "sell", "0.1", "0.05", "100")
    return FORMAT["order_events"](row)


def test_order_statuses_map_to_levels() -> None:
    partial = _order("PARTIALLY_FILLED")
    cancelled = _order("CANCELLED")
    expired = _order("EXPIRED")
    rejected = _order("VENUE_REJECTED")
    stop_rejected = _order("VENUE_REJECTED", role="protective_stop")

    assert partial == Notice(
        "trades", "◐ Partly filled: 0.05 of sell 0.1 BTC/USDT on binance (entry)"
    )
    assert cancelled is not None
    assert cancelled.level == "all"
    assert expired is not None
    assert "expired" in expired.text
    assert rejected is not None
    assert rejected.level == "trades"
    assert stop_rejected is not None
    assert stop_rejected.level == "errors"
    assert _order("SUBMITTING") is None


def test_kill_switch_off_and_venue_scope() -> None:
    on = FORMAT["kill_switch_events"]((1, "venue", "binance", "panic", "on", "R16", "system"))
    off = FORMAT["kill_switch_events"]((2, "global", None, "kill", "off", "operator", "operator"))

    assert on is not None
    assert "panic, binance" in on.text
    assert off == Notice("errors", "Kill switch off (all venues) by operator")


def test_guardian_events() -> None:
    fmt = FORMAT["guardian_events"]
    executed = fmt((1, "executed", "95.5", "BTC/USDT", "binance"))
    failed = fmt((2, "failed", None, "BTC/USDT", "binance"))

    assert executed is not None
    assert "closed BTC/USDT on binance at 95.5" in executed.text
    assert failed is not None
    assert "FAILED" in failed.text
    assert fmt((3, "registered", None, "BTC/USDT", "binance")) is None


def test_risk_rejection_survives_broken_details() -> None:
    notice = FORMAT["risk_decisions"]((1, "R9", "not json", "BTC/USDT", "buy", "1", "agent"))

    assert notice is not None
    assert notice.text.endswith("— R9")


def test_dicts_ignores_non_objects() -> None:
    assert dicts('[{"a": 1}, 2, "x"]') == [{"a": 1}]
    assert dicts('{"a": 1}') == []
    assert dicts("{") == []


def test_levels_are_cumulative() -> None:
    error = Notice("errors", "x")
    trade = Notice("trades", "x")

    assert wanted(error, "errors")
    assert wanted(error, "all")
    assert not wanted(trade, "errors")
    assert not wanted(error, "none")


def test_mismatch_summary_is_truncated() -> None:
    diffs = '[{"a": 1}, {"b": 2}, {"c": 3}, {"d": 4}]'
    notice = ReconciliationWatch()._on_result("binance", "mismatch", diffs)  # pyright: ignore[reportPrivateUsage]

    assert notice is not None
    assert "(+1 more)" in notice.text
    assert "d=4" not in notice.text
