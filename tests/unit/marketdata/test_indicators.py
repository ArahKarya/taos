from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.marketdata import indicators as ind

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _candles(rows: list[tuple[int, int, int, int, int]]) -> list[Candle]:
    return [
        Candle("p", "X/Y", "1h", T0 + timedelta(hours=i), D(o), D(h), D(lo), D(c), D(v))
        for i, (o, h, lo, c, v) in enumerate(rows)
    ]


def test_sma() -> None:
    assert ind.sma([D(1), D(2), D(3), D(4), D(5)], 3) == [D(2), D(3), D(4)]


def test_ema_seeded_with_sma() -> None:
    # alpha = 2/(3+1) = 0.5; seed = SMA(1,2,3) = 2; lalu 4 -> 3, 5 -> 4
    assert ind.ema([D(1), D(2), D(3), D(4), D(5)], 3) == [D(2), D(3), D(4)]


def test_rsi_extremes_and_balance() -> None:
    rising = [D(i) for i in range(1, 20)]
    falling = list(reversed(rising))
    zigzag = [D(10), D(11)] * 10

    assert ind.rsi(rising, 14)[-1] == D(100)
    assert ind.rsi(falling, 14)[-1] == D(0)
    assert ind.rsi(zigzag, 14)[-1] == pytest.approx(D(50), abs=D(5))  # type: ignore[arg-type]


def test_rsi_wilder_reference() -> None:
    # Hitungan manual: 15 harga, period 14, perubahan +1 x10 dan -1 x4.
    prices = [D(10)]
    for step in [1] * 10 + [-1] * 4:
        prices.append(prices[-1] + step)
    # avg_gain = 10/14, avg_loss = 4/14 -> RS = 2.5 -> RSI = 100 - 100/3.5
    expected = D(100) - D(100) / D("3.5")

    assert ind.rsi(prices, 14) == [expected]


def test_atr_constant_range() -> None:
    candles = _candles([(10, 11, 9, 10, 1)] * 20)

    assert ind.atr(candles, 14)[-1] == D(2)


def test_atr_uses_true_range_with_gaps() -> None:
    # Candle kedua gap naik: TR = max(h-l, |h-prev_c|, |l-prev_c|) = max(1, 11, 10) = 11
    candles = _candles([(10, 10, 10, 10, 1), (20, 21, 20, 21, 1)])

    assert ind.true_range(candles) == [D(11)]
    assert ind.atr(candles, 1) == [D(11)]


def test_bollinger_constant_series() -> None:
    mid, upper, lower = ind.bollinger([D(5)] * 20, 20, D(2))[-1]

    assert mid == upper == lower == D(5)


def test_bollinger_reference() -> None:
    # [2,4,4,4,5,5,7,9]: mean 5, populasi std 2
    mid, upper, lower = ind.bollinger([D(v) for v in (2, 4, 4, 4, 5, 5, 7, 9)], 8, D(2))[-1]

    assert (mid, upper, lower) == (D(5), D(9), D(1))


def test_vwap() -> None:
    candles = _candles([(1, 3, 1, 2, 10), (2, 6, 2, 4, 30)])  # typical: 2 dan 4

    assert ind.vwap(candles) == D("3.5")  # (2*10 + 4*30) / 40


def test_vwap_zero_volume() -> None:
    assert ind.vwap(_candles([(1, 1, 1, 1, 0)])) is None


@pytest.mark.parametrize("period", [0, -1])
def test_invalid_period(period: int) -> None:
    with pytest.raises(ValueError, match="period"):
        ind.sma([D(1)], period)


def test_not_enough_data_gives_empty() -> None:
    assert ind.sma([D(1), D(2)], 3) == []
    assert ind.atr(_candles([(1, 1, 1, 1, 1)]), 14) == []


def test_summary_is_compact() -> None:
    summary = ind.summarise("ema", [D(i) for i in range(100)], points=5)

    assert summary["last"] == "99"
    assert summary["points"] == ["95", "96", "97", "98", "99"]
    assert summary["count"] == 100
