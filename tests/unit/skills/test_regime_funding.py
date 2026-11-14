"""Komponen funding `regime` (perps): fungsi murni, funding diberikan eksplisit, fail-closed."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.domain.types import Candle
from taos.skills.library import evaluate_signal
from taos.skills.regime import evaluate_regime
from taos.skills.schema import Regime

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)
BOTH = frozenset({"long", "short"})
CANDLES = [
    Candle("p", "BTC/USDC", "4h", T0 + timedelta(hours=4 * i), D(100), D(101), D(99), D(100), D(1))
    for i in range(10)
]


def funding_regime(limit: str = "0.01", **kw: object) -> Regime:
    return Regime.model_validate({"type": "regime", "funding_max_pct_hour": limit, **kw})


def test_neutral_funding_allows_both_sides() -> None:
    reading = evaluate_regime(funding_regime(), CANDLES, funding=D("0.00005"))  # 0,005 %/jam

    assert reading.allowed == BOTH
    assert "funding" in reading.rationale


def test_high_positive_funding_forbids_long_only() -> None:
    reading = evaluate_regime(funding_regime(), CANDLES, funding=D("0.00015"))  # 0,015 %/jam

    assert reading.allowed == {"short"}


def test_negative_funding_below_minus_threshold_forbids_short_only() -> None:
    reading = evaluate_regime(funding_regime(), CANDLES, funding=D("-0.00015"))

    assert reading.allowed == {"long"}


def test_threshold_itself_is_still_allowed() -> None:
    assert evaluate_regime(funding_regime(), CANDLES, funding=D("0.0001")).allowed == BOTH
    assert evaluate_regime(funding_regime(), CANDLES, funding=D("-0.0001")).allowed == BOTH


def test_missing_funding_blocks_both_sides_with_a_rationale() -> None:
    reading = evaluate_regime(funding_regime(), CANDLES, funding=None)

    assert reading.allowed == frozenset()
    assert "funding unavailable" in reading.rationale


def test_funding_is_ignored_when_the_component_is_not_configured() -> None:
    spec = Regime.model_validate({"type": "regime", "er_period": 3, "er_min": "0.01"})

    # Funding yang diberikan tanpa komponennya tidak mengubah apa pun.
    assert evaluate_regime(spec, CANDLES, funding=D("0.5")) == evaluate_regime(spec, CANDLES)


def test_funding_intersects_with_other_components() -> None:
    rising = [
        Candle("p", "X/Y", "4h", T0 + timedelta(hours=4 * i), D(100 + i), D(101 + i), D(99 + i),
               D(100 + i), D(1))
        for i in range(40)
    ]  # fmt: skip
    spec = funding_regime(trend_ema=10)

    assert evaluate_regime(spec, rising, funding=D(0)).allowed == {"long"}
    assert evaluate_regime(spec, rising, funding=D("0.001")).allowed == frozenset()


def test_evaluate_signal_passes_funding_through() -> None:
    outcome = evaluate_signal(funding_regime(), CANDLES, funding=D("0.001"))

    assert outcome.allowed == {"short"}
    assert outcome.filter
    assert evaluate_signal(funding_regime(), CANDLES).allowed == frozenset()  # tanpa data
