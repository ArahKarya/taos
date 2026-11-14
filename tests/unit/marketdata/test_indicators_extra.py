"""Indikator tambahan (MACD, Donchian, simpangan baku return): nilai dari hitungan tangan."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import Candle
from taos.marketdata import indicators as ind

D = Decimal
T0 = datetime(2026, 1, 1, tzinfo=UTC)
EPS = D("1e-20")


def _candles(rows: list[tuple[int, int]]) -> list[Candle]:
    """(high, low) per candle; close = low."""
    return [
        Candle("p", "X/Y", "1h", T0 + timedelta(hours=i), D(lo), D(h), D(lo), D(lo), D(1))
        for i, (h, lo) in enumerate(rows)
    ]


def test_macd_known_values() -> None:
    # closes 1,2,4,7,11,16,22,29; EMA2 dan EMA3 (seed SMA) dihitung tangan:
    # MACD = EMA2 - EMA3 = 5/6, 19/18, ... ; sinyal EMA2 atas MACD: seed (5/6+19/18)/2 = 17/18.
    closes = [D(v) for v in (1, 2, 4, 7, 11, 16, 22, 29)]
    series = ind.macd(closes, 2, 3, 2)

    assert len(series) == 5
    line, signal, hist = series[0]
    assert abs(line - D(19) / 18) < EPS
    assert abs(signal - D(17) / 18) < EPS
    assert abs(hist - D(1) / 9) < EPS
    assert abs(series[-1][0] - D(32315) / 11664) < EPS
    assert abs(series[-1][1] - D(44405) / 17496) < EPS


def test_macd_insufficient_data_is_empty() -> None:
    assert ind.macd([D(v) for v in range(1, 4)], 2, 3, 2) == []  # 1 titik MACD < periode sinyal 2


def test_macd_rejects_bad_periods() -> None:
    with pytest.raises(ValueError, match="fast"):
        ind.macd([D(1)] * 30, 5, 5, 3)


def test_donchian_known_values() -> None:
    rows = [(10, 5), (12, 6), (11, 4), (15, 9), (13, 8)]

    assert ind.donchian(_candles(rows), 3) == [(D(12), D(4)), (D(15), D(4)), (D(15), D(4))]


def test_donchian_insufficient_data_is_empty() -> None:
    assert ind.donchian(_candles([(10, 5), (11, 6)]), 3) == []


def test_return_stdev_known_value() -> None:
    # return: 110/100-1 = 0.1 dan 99/110-1 = -0.1 -> rata-rata 0, simpangan baku populasi 0.1
    assert ind.return_stdev([D(100), D(110), D(99)], 2) == [D("0.1")]


def test_return_stdev_insufficient_or_bad_price() -> None:
    assert ind.return_stdev([D(100), D(110)], 2) == []
    with pytest.raises(ValueError, match="positive"):
        ind.return_stdev([D(100), D(0), D(5)], 2)
