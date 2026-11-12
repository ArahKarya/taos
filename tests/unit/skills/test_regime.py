"""Sumber sinyal `regime` (B52): filter deterministik atas candle tertutup, tidak pernah membuka
posisi sendiri."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from taos.domain.types import Candle
from taos.skills.library import SignalOutcome, combine, evaluate_signal, exit_holds
from taos.skills.regime import efficiency_ratio, evaluate_regime, volatility_rank
from taos.skills.schema import EmaCross, Regime, StrategySpec

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)
BOTH = frozenset({"long", "short"})


def bars(closes: Sequence[str | int], spreads: list[str] | None = None) -> list[Candle]:
    rows: list[Candle] = []
    for i, close in enumerate(closes):
        c = D(close)
        s = D(spreads[i]) if spreads else D(1)
        rows.append(Candle("paper", "BTC/USDT", "4h", T0 + timedelta(hours=4 * i), c, c + s,
                           c - s, c, D(1)))  # fmt: skip
    return rows


def regime(**kw: object) -> Regime:
    return Regime.model_validate({"type": "regime", **kw})


def test_uptrend_allows_long_only() -> None:
    reading = evaluate_regime(regime(trend_ema=10), bars([100 + i for i in range(40)]))
    assert reading.allowed == {"long"}
    assert "uptrend" in reading.rationale


def test_downtrend_allows_short_only() -> None:
    reading = evaluate_regime(regime(trend_ema=10), bars([200 - i for i in range(40)]))
    assert reading.allowed == {"short"}


def test_close_below_a_rising_ema_is_mixed_and_blocks() -> None:
    closes = [100 + i for i in range(40)] + [133]  # EMA masih naik, close sedikit di bawahnya
    reading = evaluate_regime(regime(trend_ema=10, trend_slope_bars=3), bars(closes))
    assert reading.allowed == frozenset()


def test_efficiency_ratio_maths() -> None:
    assert efficiency_ratio([D(1), D(2), D(3), D(4)]) == D(1)
    assert efficiency_ratio([D(1), D(3), D(1), D(3), D(1)]) == D(0)
    assert efficiency_ratio([D(5), D(5), D(5)]) == D(0)  # tanpa gerak = bukan tren


def test_range_market_is_blocked_by_efficiency_ratio() -> None:
    zigzag = [100 + (i % 2) * 4 for i in range(30)]
    trend = [100 + i for i in range(30)]
    assert evaluate_regime(regime(er_period=10, er_min="0.3"), bars(zigzag)).allowed == frozenset()
    assert evaluate_regime(regime(er_period=10, er_min="0.3"), bars(trend)).allowed == BOTH


def test_volatility_rank_is_a_percentile_of_recent_atr() -> None:
    assert volatility_rank([D(1), D(2), D(3), D(4)]) == D(100)
    assert volatility_rank([D(4), D(3), D(2), D(1)]) == D(0)
    assert volatility_rank([D(2), D(2), D(2)]) == D(50)  # seri datar: tengah, bukan puncak


def test_volatility_spike_above_the_band_blocks_both_sides() -> None:
    closes = [100] * 60
    spreads = ["1"] * 59 + ["30"]
    spec = regime(atr_period=5, vol_lookback=20, vol_max_pct=90)
    assert evaluate_regime(spec, bars(closes, spreads)).allowed == frozenset()
    calm = evaluate_regime(spec, bars(closes, ["1"] * 60))
    assert calm.allowed == BOTH  # ATR datar berperingkat 50%


def test_flat_volatility_ranks_in_the_middle() -> None:
    spec = regime(atr_period=5, vol_lookback=20, vol_min_pct=10, vol_max_pct=100)
    assert evaluate_regime(spec, bars([100] * 60)).allowed == BOTH


def test_quiet_market_below_min_band_is_blocked() -> None:
    closes = [100] * 60
    spreads = ["5"] * 59 + ["0.1"]
    spec = regime(atr_period=3, vol_lookback=20, vol_min_pct=50)
    assert evaluate_regime(spec, bars(closes, spreads)).allowed == frozenset()


def test_components_intersect() -> None:
    up = bars([100 + i for i in range(60)])
    spec = regime(trend_ema=10, er_period=10, er_min="0.3", atr_period=5, vol_lookback=20)
    reading = evaluate_regime(spec, up)
    assert reading.allowed == {"long"}
    assert "trend" in reading.rationale
    assert "ER" in reading.rationale


def test_not_enough_candles_blocks_fail_closed() -> None:
    reading = evaluate_regime(regime(trend_ema=50), bars([100 + i for i in range(20)]))
    assert reading.allowed == frozenset()
    assert "not enough" in reading.rationale


def test_regime_never_opens_a_position_alone() -> None:
    outcome = evaluate_signal(regime(trend_ema=10), bars([100 + i for i in range(40)]))
    assert outcome.direction is None
    assert outcome.filter
    assert combine([outcome]).direction is None
    assert exit_holds(regime(trend_ema=10), bars([200 - i for i in range(40)])) is None


def test_combine_carries_the_filter_into_allowed_sides() -> None:
    trigger = SignalOutcome("long", "crossed up")
    blocked = SignalOutcome(None, "regime down", allowed=frozenset({"short"}), filter=True)
    combined = combine([trigger, blocked])
    assert combined.direction == "long"  # pemicu tetap; runner yang menolak membuka long
    assert combined.allowed == {"short"}
    assert "regime down" in combined.rationale


def test_regime_reads_only_the_candles_it_is_given() -> None:
    """Tanpa lookahead: hasil di candle k hanya bergantung pada candle <= k."""
    history = bars([100 + i for i in range(40)])
    future = bars([100 + i for i in range(40)] + [1, 1, 1])
    spec = regime(trend_ema=10, er_period=10, atr_period=5, vol_lookback=20)
    for k in range(25, 41):
        assert evaluate_regime(spec, history[:k]) == evaluate_regime(spec, future[:k])


@pytest.mark.parametrize(
    "bad",
    [
        {},  # tanpa komponen
        {"trend_ema": 1},
        {"vol_lookback": 20, "vol_min_pct": 60, "vol_max_pct": 50},
        {"er_period": 10, "er_min": "1"},
        {"er_period": 10, "er_min": 0.3},  # float ditolak: uang/rasio = Decimal
        {"trend_ema": 10, "extra": 1},
    ],
)
def test_regime_schema_rejects_bad_configs(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        regime(**bad)


def _spec(signals: list[dict[str, object]]) -> StrategySpec:
    return StrategySpec.model_validate({
        "name": "x", "description": "d", "version": "1.0.0", "signals": signals,
        "stop": {"type": "pct_stop", "pct": "2"}, "sizing": {"type": "fixed_pct", "pct": "1"},
        "symbols": ["BTC/USDT"], "timeframe": "4h", "schedule": "5 */4 * * *",
    })  # fmt: skip


def test_strategy_needs_a_trigger_besides_regime() -> None:
    with pytest.raises(ValidationError, match="trigger"):
        _spec([{"type": "regime", "trend_ema": 50}])
    spec = _spec(
        [{"type": "regime", "trend_ema": 200}, {"type": "ema_cross", "fast": 5, "slow": 9}]
    )
    assert isinstance(spec.signals[1], EmaCross)
    assert spec.lookback >= 200 + 5  # regime menentukan berapa candle diambil


def test_regime_lookback_covers_volatility_window() -> None:
    spec = _spec([
        {"type": "regime", "atr_period": 14, "vol_lookback": 100},
        {"type": "ema_cross", "fast": 5, "slow": 9},
    ])  # fmt: skip
    assert spec.lookback >= 14 + 100


def test_regime_example_strategy_parses() -> None:
    from pathlib import Path  # noqa: PLC0415

    from taos.skills.loader import parse_strategy  # noqa: PLC0415

    path = Path(__file__).parents[3] / "src/taos/skills/examples/regime-ema-trend-4h/SKILL.md"
    strategy = parse_strategy(path.read_text(encoding="utf-8"), path)
    first, trigger = strategy.spec.signals
    assert isinstance(first, Regime)
    assert first.er_min == D("0.25")
    assert isinstance(trigger, EmaCross)
    assert strategy.spec.lookback >= 14 + 100
    assert "type: event" in strategy.playbook  # varian event didokumentasikan
