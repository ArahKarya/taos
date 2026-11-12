"""U4a (B61): klasifikasi perubahan setelan, diff, bagian langsung vs ditunda."""

from decimal import Decimal

import pytest

from taos.config.loader import parse_config
from taos.settings.fields import BY_PATH, FIELDS, bounds, current_value, default_value, spec_for
from taos.settings.patch import Change, Plan, PlanError, Staged, apply_staged, classify, plan
from taos.settings.yamltext import dump_raw, load_raw

TEXT = """# komentar
mode: live_micro
equity_allocation: 300
venues:
  binance: {type: ccxt, exchange: binance, testnet: true}
risk:
  allowlist:
    binance: [BTC/USDT, ETH/USDT]
  max_order_pct: 2.0
"""


def _plan(changes: list[Change], *, delay: bool = True) -> Plan:
    return plan(load_raw(TEXT), parse_config(TEXT), changes, delay=delay)


def test_every_field_resolves_against_the_schema() -> None:
    config = parse_config(TEXT)
    for spec in FIELDS:
        current_value(config, spec)
        default_value(spec)
        bounds(spec)
    assert bounds(BY_PATH["risk.max_order_pct"]) == (Decimal(0), Decimal(100))
    assert spec_for("mode") is None
    assert spec_for("dashboard.operators") is None
    assert spec_for("venues.binance.testnet") is None
    assert spec_for("risk.allowlist.binance") is not None
    assert spec_for("risk.allowlist.../x") is None


@pytest.mark.parametrize(
    ("path", "old", "new", "verdict"),
    [
        ("risk.max_order_pct", Decimal(2), Decimal("2.1"), "loosens"),
        ("risk.max_order_pct", Decimal(2), Decimal("1.9"), "tightens"),
        ("risk.min_stop_atr_mult", Decimal("0.5"), Decimal("0.4"), "loosens"),
        ("risk.transient_cooldown_s", 60, 30, "loosens"),
        ("risk.require_stop_loss", True, False, "loosens"),
        ("risk.require_stop_loss", False, True, "tightens"),
        ("shutdown.cancel_open_entries", True, False, "loosens"),
        # Review L1: notifikasi lebih sedikit = pemantauan lebih longgar.
        ("gateway.telegram.notify_level", "trades", "all", "tightens"),
        ("gateway.telegram.notify_level", "trades", "errors", "loosens"),
        ("gateway.telegram.notify_level", "all", "none", "loosens"),
        ("gateway.telegram.notify_level", "none", "errors", "tightens"),
        ("gateway.telegram.daily_summary_at", "07:00", "21:30", "neutral"),
        ("risk.max_order_pct", Decimal(2), Decimal("2.0"), "unchanged"),
    ],
)
def test_classification(path: str, old: object, new: object, verdict: str) -> None:
    assert classify(BY_PATH[path], old, new) == verdict


def test_tightening_is_applied_now_and_loosening_is_staged_in_live() -> None:
    found = _plan([Change("risk.max_order_pct", "1.5"), Change("risk.daily_loss_pct", "4")])

    assert [(r.path, r.direction, r.applied) for r in found.rows] == [
        ("risk.max_order_pct", "tightens", "now"),
        ("risk.daily_loss_pct", "loosens", "staged"),
    ]
    assert found.now_raw["risk"]["max_order_pct"] == Decimal("1.5")
    assert "daily_loss_pct" not in found.now_raw["risk"]  # ditunda: TIDAK di berkas
    assert found.full_raw["risk"]["daily_loss_pct"] == Decimal(4)
    assert found.staged == (Staged("risk.daily_loss_pct", "set", "4", "3"),)


def test_loosening_is_applied_now_outside_live() -> None:
    found = _plan([Change("risk.daily_loss_pct", "4")], delay=False)

    assert found.rows[0].applied == "now"
    assert found.staged == ()


def test_allowlist_removal_now_addition_staged() -> None:
    found = _plan([Change("risk.allowlist.binance", ["BTC/USDT", "SOL/USDT"])])

    removal, addition = found.rows
    assert (removal.direction, removal.applied) == ("tightens", "now")
    assert removal.removed == ("ETH/USDT",)
    assert (addition.direction, addition.applied) == ("loosens", "staged")
    assert addition.added == ("SOL/USDT",)
    assert found.now_raw["risk"]["allowlist"]["binance"] == ["BTC/USDT"]
    assert found.staged[0].op == "allowlist_add"
    later = apply_staged(found.now_raw, found.staged)
    assert later["risk"]["allowlist"]["binance"] == ["BTC/USDT", "SOL/USDT"]


def test_unknown_venue_and_non_editable_paths_are_refused() -> None:
    with pytest.raises(PlanError) as caught:
        _plan([Change("risk.allowlist.kraken", ["BTC/USDT"])])
    assert caught.value.code == "unknown_venue"
    with pytest.raises(PlanError) as caught:
        _plan([Change("mode", "live")])
    assert caught.value.code == "not_editable"


def test_rewrite_keeps_numbers_exact_and_round_trips() -> None:
    found = _plan([Change("risk.max_order_pct", "1.25")])
    text = dump_raw(found.now_raw, "config.yaml.X")

    assert text.startswith("# Written by taos")
    assert "max_order_pct: 1.25" in text
    assert "equity_allocation: 300" in text
    assert "!!" not in text
    reparsed = parse_config(text)
    assert reparsed.risk.max_order_pct == Decimal("1.25")
    assert reparsed.risk.allowlist == {"binance": ("BTC/USDT", "ETH/USDT")}
    assert "# komentar" not in text  # komentar TIDAK dipertahankan (B61): ada di backup


def test_notification_loosening_is_monitoring_and_staged_in_live() -> None:
    """Review L1: menurunkan notify_level ditunda di live seperti pelonggaran risiko."""
    spec = BY_PATH["gateway.telegram.notify_level"]
    assert (spec.direction, spec.limit_kind) == ("order_loosens", "monitoring")
    config = parse_config("mode: paper\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n")
    raw = load_raw("mode: paper\n")
    found = plan(raw, config, [Change("gateway.telegram.notify_level", "none")], delay=True)
    assert [r.applied for r in found.rows] == ["staged"]
