from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.skills.library import (
    SignalOutcome,
    combine,
    evaluate_signal,
    exit_holds,
    position_size,
    stop_price,
)
from taos.skills.schema import (
    AtrStop,
    Breakout,
    EmaCross,
    FixedPct,
    PctStop,
    RiskPerTrade,
    RsiReversion,
)

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def candles(closes: list[str], spread: str = "1") -> list[Candle]:
    rows = []
    for i, close in enumerate(closes):
        c = D(close)
        rows.append(Candle("paper", "BTC/USDT", "4h", T0 + timedelta(hours=4 * i), c, c + D(spread),
                           c - D(spread), c, D(1)))  # fmt: skip
    return rows


def test_ema_cross_up_and_down() -> None:
    spec = EmaCross(type="ema_cross", fast=2, slow=4)
    falling = [str(110 - i) for i in range(8)]

    assert evaluate_signal(spec, candles([*falling, "130"])).direction == "long"
    assert evaluate_signal(spec, candles([*falling, "101"])).direction is None
    rising = [str(100 + i) for i in range(8)]
    assert evaluate_signal(spec, candles([*rising, "80"])).direction == "flat"


def test_ema_cross_needs_history() -> None:
    outcome = evaluate_signal(EmaCross(type="ema_cross", fast=2, slow=4), candles(["1", "2"]))

    assert outcome.direction is None
    assert "not enough" in outcome.rationale


def test_rsi_reversion_levels() -> None:
    spec = RsiReversion(type="rsi_reversion", period=3, low=D(30), high=D(70))

    assert evaluate_signal(spec, candles(["10", "9", "8", "7", "6"])).direction == "long"
    assert evaluate_signal(spec, candles(["6", "7", "8", "9", "10"])).direction == "flat"
    assert evaluate_signal(spec, candles(["6"])).direction is None


def test_breakout() -> None:
    spec = Breakout(type="breakout", lookback=3)
    base = ["100", "100", "100"]

    assert evaluate_signal(spec, candles([*base, "105"])).direction == "long"
    assert evaluate_signal(spec, candles([*base, "95"])).direction == "flat"
    assert evaluate_signal(spec, candles([*base, "100"])).direction is None
    assert evaluate_signal(spec, candles(base)).direction is None


def test_combine_requires_all_long_and_any_flat_exits() -> None:
    long, flat, none = (
        SignalOutcome("long", "a"),
        SignalOutcome("flat", "b"),
        SignalOutcome(None, ""),
    )

    assert combine([long, long]).direction == "long"
    assert combine([long, none]).direction is None
    assert combine([long, flat]).direction == "flat"
    assert combine([]).direction is None


def test_stops() -> None:
    rows = candles(["100"] * 20, spread="2")  # true range 4

    assert stop_price(PctStop(type="pct_stop", pct=D(2)), D(100), rows) == D(98)
    assert stop_price(AtrStop(type="atr_stop", period=14, mult=D(2)), D(100), rows) == D(92)
    with pytest.raises(ValueError, match="not enough"):
        stop_price(AtrStop(type="atr_stop", period=14, mult=D(2)), D(100), rows[:3])
    with pytest.raises(ValueError, match="below zero"):
        stop_price(AtrStop(type="atr_stop", period=14, mult=D(50)), D(100), rows)


def test_sizing() -> None:
    risk = RiskPerTrade(type="risk_per_trade", pct=D("0.5"))

    # 0.5% dari 1000 = 5 USDT risiko; jarak stop 4 -> 1.25 unit.
    assert position_size(risk, equity=D(1000), entry=D(100), stop=D(96)) == D("1.25")
    assert position_size(FixedPct(type="fixed_pct", pct=D(10)), equity=D(1000), entry=D(100),
                         stop=D(96)) == D(1)  # fmt: skip
    with pytest.raises(ValueError, match="below entry"):
        position_size(risk, equity=D(1000), entry=D(100), stop=D(100))


def test_exit_holds_is_state_not_event() -> None:
    ema = EmaCross(type="ema_cross", fast=2, slow=4)
    falling = [str(110 - i) for i in range(10)]

    assert exit_holds(ema, candles(falling)) is not None  # sudah di bawah, tanpa persilangan baru
    assert exit_holds(ema, candles([str(100 + i) for i in range(10)])) is None
    rsi = RsiReversion(type="rsi_reversion", period=3)
    assert exit_holds(rsi, candles(["6", "7", "8", "9", "10"])) is not None
    assert exit_holds(rsi, candles(["10", "9", "8", "7", "6"])) is None
    breakout = Breakout(type="breakout", lookback=3)
    assert exit_holds(breakout, candles(["100", "100", "100", "95"])) is not None
    assert exit_holds(breakout, candles(["100", "100", "100", "100"])) is None
    assert exit_holds(breakout, candles(["100"])) is None
