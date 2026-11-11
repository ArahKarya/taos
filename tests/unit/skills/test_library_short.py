"""F6-5 (#107): stop, sizing, dan kondisi bullish untuk posisi short."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.skills.library import bullish_holds, position_size, stop_price
from taos.skills.schema import AtrStop, Breakout, PctStop, RiskPerTrade

D = Decimal


def _candles(closes: list[int]) -> list[Candle]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return [Candle("p", "B/U", "1h", start + timedelta(hours=i), D(c), D(c) + 1, D(c) - 1, D(c),
                   D(1)) for i, c in enumerate(closes)]  # fmt: skip


def test_short_stops_sit_above_entry() -> None:
    assert stop_price(PctStop(type="pct_stop", pct=D(2)), D(100), [], "short") == D(102)
    atr = stop_price(AtrStop(type="atr_stop", period=3, mult=D(2)), D(100),
                     _candles([100] * 10), "short")  # fmt: skip
    assert atr > D(100)


def test_short_sizing_uses_the_distance_above_entry() -> None:
    spec = RiskPerTrade(type="risk_per_trade", pct=D(1))

    qty = position_size(spec, equity=D(1000), entry=D(100), stop=D(105), side="short")

    assert qty == D(2)
    with pytest.raises(ValueError, match="above entry"):
        position_size(spec, equity=D(1000), entry=D(100), stop=D(95), side="short")


def test_breakout_above_the_range_is_bullish() -> None:
    spec = Breakout(type="breakout", lookback=3)

    assert bullish_holds(spec, _candles([100, 100, 100, 104])) is not None
    assert bullish_holds(spec, _candles([100, 100, 100, 100])) is None
