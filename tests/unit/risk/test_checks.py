import json
from datetime import timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Position
from taos.risk.checks import classify, committed_exposure
from taos.risk.engine import RiskDecision
from taos.risk.snapshot import ActiveOrder, KillState, RiskLimits
from taos.venues.base import VenueCapabilities
from tests.unit.risk import factory as f

D = Decimal


def _decide(intent: object = None, snap: object = None, **risk: object) -> RiskDecision:
    return f.engine(**risk).evaluate(intent or f.intent(), snap or f.snapshot())  # type: ignore[arg-type]


def _check(decision: RiskDecision, name: str) -> object:
    return next(c for c in decision.checks if c.name == name)


def test_baseline_is_approved() -> None:
    decision = _decide()

    assert decision.approved, decision.reason
    assert decision.intent_kind == "opening"
    assert decision.failed_check is None
    assert decision.kill_triggers == ()
    assert decision.config_hash == "h" * 64


def test_all_checks_run_and_are_logged() -> None:
    decision = _decide(f.intent(symbol="DOGE/USDT"))

    names = [c.name for c in decision.checks]
    assert names[:3] == ["SANITY", "R1", "COOLDOWN"]
    assert names[-1] == "R19"
    assert len(names) == 21
    rows = json.loads(decision.details_json())
    assert {row["check"] for row in rows} == set(names)
    assert decision.failed_check == "R3"
    assert decision.reason.startswith("R3:")


def test_classification() -> None:
    assert classify(f.intent()) == "opening"
    assert classify(f.reduce("agent")) == "reducing_agent"
    assert classify(f.reduce("operator")) == "reducing_trusted"
    assert classify(f.reduce("guardian")) == "reducing_trusted"


# --- kegagalan per pemeriksaan -------------------------------------------------------------


@pytest.mark.parametrize(
    ("snap_overrides", "intent_overrides", "risk", "expected"),
    [
        ({"kill": KillState(global_mode="kill")}, {}, {}, "R1"),
        ({"kill": KillState(venues={"paper": "panic"})}, {}, {}, "R1"),
        ({"cooldown_until": f.NOW + timedelta(seconds=30)}, {}, {}, "COOLDOWN"),
        ({"venue_kinds": {"paper": "ccxt"}}, {}, {}, "R2"),
        ({}, {"venue": "nowhere"}, {}, "R2"),
        # Live tidak pernah memakai venue paper; backtest menilai sebagai simulasi (mode paper).
        ({"mode": "live_micro"}, {}, {}, "R2"),
        ({"mode": "live"}, {}, {}, "R2"),
        ({}, {"symbol": "DOGE/USDT"}, {}, "R3"),
        ({"quotes": {"BTC/USDT": f.quote(age_s=11)}}, {}, {}, "R4"),
        ({"quotes": {}}, {}, {}, "R4"),
        ({"reconciliation_ok": {"paper": False}}, {}, {}, "R5"),
        ({"pending_tx_fees": {"paper": 1}}, {}, {}, "R5"),  # B56: fee on-chain tertunda
        ({}, {"qty": D("0.000015")}, {}, "R6"),
        ({}, {"type": "limit", "limit_price": D("101.50")}, {}, "R7"),
        ({"books": {}}, {}, {}, "R7"),
        ({}, {"qty": D("0.25"), "attached_stop_loss": D("98.00")}, {}, "R8"),
        ({"orders_last_minute": 6}, {}, {}, "R14"),
        ({"orders_today": 100}, {}, {}, "R14"),
        ({"equity": D(969)}, {}, {}, "R15"),
        ({"peak_equity": D(1200), "day_start_equity": D(1000), "equity": D(990)}, {}, {}, "R16"),
        ({"llm_cost_today": D(21)}, {}, {}, "R17"),
        ({}, {"attached_stop_loss": None}, {}, "R18"),
        ({}, {"attached_stop_loss": D("100.50")}, {}, "R18"),
        ({}, {"attached_stop_loss": D("99.99")}, {}, "R18"),
        ({}, {"attached_stop_loss": D("99.50")}, {}, "R18"),
        ({"atr": {}}, {}, {}, "R18"),
        ({}, {"qty": D("0.19"), "attached_stop_loss": D("40.00")}, {}, "R19"),
    ],
)
def test_each_check_rejects(
    snap_overrides: dict[str, object],
    intent_overrides: dict[str, object],
    risk: dict[str, object],
    expected: str,
) -> None:
    decision = _decide(f.intent(**intent_overrides), f.snapshot(**snap_overrides), **risk)

    assert not decision.approved
    assert decision.failed_check == expected, decision.reason


def test_r7_passive_limit_is_fine() -> None:
    assert _decide(
        f.intent(type="limit", limit_price=D("99.00"), attached_stop_loss=D(96))
    ).approved


def test_r8_tighter_without_native_stop() -> None:
    snap = f.snapshot(capabilities={"paper": VenueCapabilities(native_stop=False)})
    intent = f.intent(qty=D("0.15"), attached_stop_loss=D("98.00"))  # 15 USDT: >1%, <2%

    assert _decide(intent).approved
    decision = _decide(intent, snap)
    assert decision.failed_check == "R8"
    assert _check(decision, "R8").limit == "10"  # type: ignore[attr-defined]


def test_r8_live_micro_floor_and_cap() -> None:
    venue = {"paper": "ccxt"}
    small = f.snapshot(
        mode="live_micro",
        venue_kinds=venue,
        equity=D(100),
        day_start_equity=D(100),
        peak_equity=D(100),
        llm_cost_today=D(0),
    )
    # 2% dari 100 = 2, tapi lantai = 1.25 x min_notional 5 = 6.25
    decision = _decide(
        f.intent(qty=D("0.06"), attached_stop_loss=D("98.50")),
        small,
        max_risk_per_trade_pct="5",
        max_asset_exposure_pct="10",
    )
    assert _check(decision, "R8").limit == "6.25"  # type: ignore[attr-defined]

    big = f.snapshot(
        mode="live_micro",
        venue_kinds=venue,
        equity=D(100_000),
        day_start_equity=D(100_000),
        peak_equity=D(100_000),
    )
    capped = _decide(f.intent(), big)
    assert _check(capped, "R8").limit == "15"  # type: ignore[attr-defined]


def test_r9_counts_positions_and_active_orders() -> None:
    snap = f.snapshot(
        positions=(Position("paper", "BTC/USDT", D("0.5"), D(100)),),
        active_orders=(ActiveOrder("paper", "BTC/USDT", "buy", D("0.45"), D(100), False),),
    )

    decision = _decide(f.intent(qty=D("0.1"), attached_stop_loss=D("98.00")), snap)

    # 0.5*100 + 0.45*100 + 0.1*100.01 = 105.001 > 100
    assert decision.failed_check == "R9"


def test_reduce_only_orders_do_not_lower_committed_exposure() -> None:
    snap = f.snapshot(
        positions=(Position("paper", "BTC/USDT", D("0.9"), D(100)),),
        active_orders=(ActiveOrder("paper", "BTC/USDT", "sell", D("0.9"), D(100), True),),
    )

    assert committed_exposure(snap, "BTC/USDT") == D(90)
    assert (
        _decide(f.intent(qty=D("0.15"), attached_stop_loss=D("98.00")), snap).failed_check == "R9"
    )


def test_r10_gross_across_assets() -> None:
    snap = f.snapshot(
        positions=(
            Position("paper", "BTC/USDT", D("0.95"), D(100)),
            Position("paper", "ETH/USDT", D("0.95"), D(100)),
            Position("paper", "SOL/USDT", D("0.95"), D(100)),
        ),
    )

    assert (
        _decide(
            f.intent(symbol="ETH/USDT", qty=D("0.16"), attached_stop_loss=D(98)),
            snap,
            max_asset_exposure_pct="30",
        ).failed_check
        == "R10"
    )


def test_r13_thin_book() -> None:
    assert _decide(snap=f.snapshot(books={"BTC/USDT": f.book(depth="1")})).failed_check == "R13"


def test_r17_unpriced_blocks_outside_paper() -> None:
    paper = f.snapshot(llm_unpriced_today=True)
    live = f.snapshot(mode="live", venue_kinds={"paper": "ccxt"}, llm_unpriced_today=True)

    assert _decide(snap=paper).approved
    assert _decide(snap=live).failed_check == "R17"


def test_r17_live_budget_from_ratio() -> None:
    limits = RiskLimits.from_config(f.config())

    assert limits.llm_budget("live", D(6000)) == D(20)  # 6000 x 10% / 30 (B10)
    assert limits.llm_budget("paper", D(6000)) == D(20)


def test_r19_counts_round_trip_fees() -> None:
    # 0.1 BTC, entry 100.01, stop 97 -> 0.301 + 10.001 * 0.001 * 2 = 0.321002
    decision = _decide()

    assert _check(decision, "R19").value == "0.321002"  # type: ignore[attr-defined]


def test_stop_not_required_still_needs_bounded_loss() -> None:
    decision = _decide(f.intent(attached_stop_loss=None), require_stop_loss=False)

    assert _check(decision, "R18").passed  # type: ignore[attr-defined]
    assert decision.failed_check == "R19"


def test_sell_side_stop_rules() -> None:
    # Sell pembuka hanya sah di venue yang bisa short; aritmetika sisi jual tetap harus benar.
    snap = f.snapshot(venue_markets={"paper": "perp"})
    good = f.intent(side="sell", attached_stop_loss=D("103.00"))
    inside_spread = f.intent(side="sell", attached_stop_loss=D("100.00"))

    assert _decide(good, snap).approved
    assert _decide(inside_spread, snap).failed_check == "R18"


# --- kill switch dan order pengurang -------------------------------------------------------


def test_daily_loss_triggers_kill_even_for_reducing() -> None:
    snap = f.snapshot(equity=D(960), positions=(f.long_position(),))

    opening = _decide(f.intent(), snap)
    reducing = _decide(f.reduce("agent"), snap)

    assert opening.failed_check == "R15"
    assert opening.kill_triggers == ("R15",)
    assert reducing.approved
    assert reducing.kill_triggers == ("R15",)


def test_reducing_allowed_under_kill() -> None:
    snap = f.snapshot(kill=KillState(global_mode="panic"), positions=(f.long_position(),))

    assert _decide(f.reduce("agent"), snap).approved
    assert _decide(f.reduce("operator"), snap).approved


def test_reducing_agent_uses_emergency_slippage() -> None:
    snap = f.snapshot(positions=(f.long_position(),))
    two_pct_below = f.reduce("agent", type="limit", limit_price=D("98.00"))
    four_pct_below = f.reduce("agent", type="limit", limit_price=D("96.00"))

    assert _decide(two_pct_below, snap).approved
    assert _decide(four_pct_below, snap).failed_check == "R7"


@pytest.mark.parametrize(
    ("snap_overrides", "qty", "side", "expected"),
    [
        ({}, "0.5", "sell", "SANITY"),  # tanpa posisi
        ({"positions": (f.long_position(),)}, "0.6", "sell", "SANITY"),
        ({"positions": (f.long_position(),)}, "0.5", "buy", "SANITY"),
    ],
)
def test_reducing_sanity(
    snap_overrides: dict[str, object], qty: str, side: str, expected: str
) -> None:
    intent = f.intent(
        side=side, qty=D(qty), reduce_only=True, origin="operator", attached_stop_loss=None
    )

    assert _decide(intent, f.snapshot(**snap_overrides)).failed_check == expected


def test_trusted_reducing_skips_r4_r7_r13() -> None:
    snap = f.snapshot(
        positions=(f.long_position(),),
        quotes={},
        books={},
        cooldown_until=f.NOW + timedelta(minutes=5),
        reconciliation_ok={"paper": False},
    )

    decision = _decide(f.reduce("guardian"), snap)

    assert decision.approved, decision.reason
    skipped = {c.name for c in decision.checks if not c.applicable}
    assert {"R4", "R7", "R13", "COOLDOWN", "R5", "R8", "R18", "R19"} <= skipped


def test_reducing_still_obeys_allowlist_and_validity() -> None:
    snap = f.snapshot(positions=(f.long_position(symbol="DOGE/USDT"),))

    decision = _decide(f.reduce("operator", symbol="DOGE/USDT"), snap)

    assert decision.failed_check == "R3"


# --- batas strategi ------------------------------------------------------------------------


def test_strategy_overrides_only_tighten() -> None:
    limits = RiskLimits.from_config(f.config())

    tighter = limits.tightened({"max_order_pct": D(1)})
    assert tighter.config.max_order_pct == D(1)
    with pytest.raises(ValueError, match="loosen"):
        limits.tightened({"max_order_pct": D(5)})
    with pytest.raises(ValueError, match="not a numeric"):
        limits.tightened({"allowlist": D(1)})


def test_min_stop_atr_mult_tightens_upwards() -> None:
    """Jarak stop minimum: nilai lebih BESAR lebih ketat; menurunkannya melonggarkan (B12)."""
    limits = RiskLimits.from_config(f.config())
    current = limits.config.min_stop_atr_mult

    assert limits.tightened({"min_stop_atr_mult": current * 2}).config.min_stop_atr_mult == (
        current * 2
    )
    with pytest.raises(ValueError, match="loosen"):
        limits.tightened({"min_stop_atr_mult": current / 2})


@pytest.mark.parametrize("name", ["max_price_age_s", "max_orders_per_day", "require_stop_loss"])
def test_non_decimal_limits_cannot_be_overridden(name: str) -> None:
    with pytest.raises(ValueError, match="not a numeric"):
        RiskLimits.from_config(f.config()).tightened({name: D(1)})


@pytest.mark.parametrize(
    "name", ["emergency_slippage_pct", "max_book_share_pct", "daily_loss_pct", "max_drawdown_pct"]
)
def test_limits_that_affect_exits_or_the_kill_switch_cannot_be_overridden(name: str) -> None:
    """Memperketatnya bisa mengunci strategi di posisinya atau mematikan seluruh profil."""
    limits = RiskLimits.from_config(f.config())
    current = getattr(limits.config, name)

    with pytest.raises(ValueError, match="cannot be overridden"):
        limits.tightened({name: current / 2})


def test_decision_cooldown_flag() -> None:
    stale = _decide(snap=f.snapshot(quotes={"BTC/USDT": f.quote(age_s=60)}))
    policy = _decide(f.intent(symbol="DOGE/USDT"))

    assert stale.cooldown
    assert not policy.cooldown
    assert not _decide().cooldown


# --- regresi dari review silang (B15) ------------------------------------------------------


def test_trigger_orders_are_sized_at_the_trigger_price() -> None:
    buy_stop = f.intent(
        type="stop_market", qty=D("0.19"), trigger_price=D(1000), attached_stop_loss=D(98)
    )
    decision = _decide(buy_stop)

    assert decision.failed_check == "R8"
    assert _check(decision, "R8").value == "190"  # type: ignore[attr-defined]


def test_stop_limit_buy_sized_at_the_higher_of_limit_and_trigger() -> None:
    order = f.intent(
        type="stop_limit",
        qty=D("0.19"),
        trigger_price=D(101),
        limit_price=D(150),
        attached_stop_loss=D(98),
    )

    assert _check(_decide(order), "R8").value == "28.5"  # type: ignore[attr-defined]


def test_protective_sell_stop_far_below_market_is_allowed() -> None:
    snap = f.snapshot(positions=(f.long_position(),))

    assert _decide(f.reduce("agent", type="stop_market", trigger_price=D(50)), snap).approved


def test_limit_buy_stop_must_be_below_the_limit_not_the_ask() -> None:
    # Limit 99 terisi <= 99; stop 99.5 berada di atas harga fill: sisi salah.
    order = f.intent(type="limit", limit_price=D(99), attached_stop_loss=D("99.50"))

    decision = _decide(order)

    assert decision.failed_check == "R18"
    assert "wrong side" in decision.reason


@pytest.mark.parametrize("age_s", [-3600, -3])
def test_future_dated_quotes_are_rejected(age_s: float) -> None:
    decision = _decide(snap=f.snapshot(quotes={"BTC/USDT": f.quote(age_s=age_s)}))

    assert decision.failed_check == "R4"
    assert "future" in decision.reason


def test_small_clock_skew_is_tolerated() -> None:
    assert _decide(snap=f.snapshot(quotes={"BTC/USDT": f.quote(age_s=-1)})).approved


def test_stale_order_book_is_rejected() -> None:
    old = f.book()
    stale = f.replace(old, source_ts=f.NOW - timedelta(minutes=5))

    decision = _decide(snap=f.snapshot(books={"BTC/USDT": stale}))

    assert decision.failed_check == "R7"
    assert "book" in decision.reason


@pytest.mark.parametrize("origin", ["agent", "operator", "guardian"])
def test_reduce_capacity_counts_active_reduce_orders(origin: str) -> None:
    covered = ActiveOrder("paper", "BTC/USDT", "sell", D("0.4"), D(97), True)
    snap = f.snapshot(positions=(f.long_position("0.5"),), active_orders=(covered,))

    assert _decide(f.reduce(origin, "0.1"), snap).approved
    assert _decide(f.reduce(origin, "0.2"), snap).failed_check == "SANITY"


def test_live_micro_without_native_stop_keeps_one_percent_cap() -> None:
    snap = f.snapshot(
        mode="live_micro",
        venue_kinds={"paper": "ccxt"},
        capabilities={"paper": VenueCapabilities(native_stop=False)},
        market_rules={"BTC/USDT": f.replace(f.rules(), min_notional=D(10))},
        equity=D(100),
        day_start_equity=D(100),
        peak_equity=D(100),
    )

    decision = _decide(
        f.intent(qty=D("0.12"), attached_stop_loss=D("98.50")), snap, max_risk_per_trade_pct="5"
    )

    assert decision.failed_check == "R8"
    assert _check(decision, "R8").limit == "1"  # type: ignore[attr-defined]


def test_spot_cannot_open_short() -> None:
    held = f.snapshot(positions=(f.long_position("0.05"),))

    assert _decide(f.intent(side="sell", attached_stop_loss=D(103))).failed_check == "R6"
    assert _decide(f.intent(side="sell", attached_stop_loss=D(103)), held).failed_check == "R6"


def test_daily_loss_trips_when_touched() -> None:
    decision = _decide(snap=f.snapshot(equity=D(970)))  # tepat 3%

    assert decision.failed_check == "R15"
    assert decision.kill_triggers == ("R15",)


def test_incomplete_equity_blocks_openings_without_tripping_kill() -> None:
    # Posisi tanpa quote segar: "rugi" 30% bisa palsu, jadi tidak boleh memicu kill switch.
    snap = f.snapshot(equity=D(700), equity_complete=False, positions=(f.long_position(),))

    opening = _decide(f.intent(), snap)
    reducing = _decide(f.reduce("agent"), snap)

    assert opening.failed_check == "R15"
    assert opening.kill_triggers == ()
    assert reducing.approved
    assert reducing.kill_triggers == ()


def test_unreadable_llm_cost_ledger_blocks_openings_only() -> None:
    snap = f.snapshot(llm_cost_unknown=True, positions=(f.long_position(),))

    assert _decide(f.intent(), snap).failed_check == "R17"
    assert _decide(f.reduce("agent"), snap).approved


def test_pending_tx_fee_blocks_opening_only_with_its_own_reason() -> None:
    snap = f.snapshot(pending_tx_fees={"paper": 2, "other": 0})

    opening = _decide(f.intent(), snap)
    closing = _decide(f.intent(side="sell", qty=D("0.01"), reduce_only=True,
                               attached_stop_loss=None), snap)  # fmt: skip

    assert opening.failed_check == "R5"
    assert "unbooked transaction fee pending (2)" in opening.reason
    assert all(c.name != "R5" or c.passed for c in closing.checks)
