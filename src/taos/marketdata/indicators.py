"""Indikator teknikal deterministik dalam `Decimal` (FR-MD-04).

Fungsi seri mengembalikan nilai mulai dari titik pertama yang lengkap (panjang
`len(values) - period + 1`); data kurang dari `period` menghasilkan daftar kosong.
"""

from collections.abc import Sequence
from decimal import Decimal
from itertools import pairwise

from taos.domain.types import Candle

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


def _check_period(period: int) -> None:
    if period < 1:
        raise ValueError("period must be >= 1")


def sma(values: Sequence[Decimal], period: int) -> list[Decimal]:
    _check_period(period)
    return [sum(values[i - period : i], _ZERO) / period for i in range(period, len(values) + 1)]


def ema(values: Sequence[Decimal], period: int) -> list[Decimal]:
    """EMA diawali SMA `period` pertama; alpha = 2 / (period + 1)."""
    _check_period(period)
    if len(values) < period:
        return []
    alpha = Decimal(2) / (period + 1)
    result = [sum(values[:period], _ZERO) / period]
    for value in values[period:]:
        result.append(result[-1] + alpha * (value - result[-1]))
    return result


def _wilder(values: Sequence[Decimal], period: int) -> list[Decimal]:
    """Rata-rata Wilder: awal rata-rata sederhana, lalu (prev * (n-1) + x) / n."""
    if len(values) < period:
        return []
    result = [sum(values[:period], _ZERO) / period]
    for value in values[period:]:
        result.append((result[-1] * (period - 1) + value) / period)
    return result


def rsi(closes: Sequence[Decimal], period: int = 14) -> list[Decimal]:
    _check_period(period)
    changes = [b - a for a, b in pairwise(closes)]
    gains = _wilder([max(c, _ZERO) for c in changes], period)
    losses = _wilder([max(-c, _ZERO) for c in changes], period)
    result: list[Decimal] = []
    for gain, loss in zip(gains, losses, strict=True):
        if loss == 0:
            result.append(_HUNDRED if gain > 0 else Decimal(50))
        else:
            result.append(_HUNDRED - _HUNDRED / (1 + gain / loss))
    return result


def true_range(candles: Sequence[Candle]) -> list[Decimal]:
    return [
        max(c.high - c.low, abs(c.high - prev.close), abs(c.low - prev.close))
        for prev, c in pairwise(candles)
    ]


def atr(candles: Sequence[Candle], period: int = 14) -> list[Decimal]:
    _check_period(period)
    return _wilder(true_range(candles), period)


def bollinger(
    values: Sequence[Decimal], period: int = 20, k: Decimal = Decimal(2)
) -> list[tuple[Decimal, Decimal, Decimal]]:
    """(tengah, atas, bawah) dengan simpangan baku populasi."""
    _check_period(period)
    bands: list[tuple[Decimal, Decimal, Decimal]] = []
    for i in range(period, len(values) + 1):
        window = values[i - period : i]
        mean = sum(window, _ZERO) / period
        std = (sum(((v - mean) ** 2 for v in window), _ZERO) / period).sqrt()
        bands.append((mean, mean + k * std, mean - k * std))
    return bands


def macd(
    closes: Sequence[Decimal], fast: int = 12, slow: int = 26, signal: int = 9
) -> list[tuple[Decimal, Decimal, Decimal]]:
    """(garis MACD, garis sinyal, histogram) per titik lengkap; data kurang = daftar kosong.

    MACD = EMA(fast) - EMA(slow); sinyal = EMA(signal) atas garis MACD. Seri berakhir di close
    terakhir, jadi panggil hanya dengan close dari candle tertutup.
    """
    _check_period(signal)
    if not 1 <= fast < slow:
        raise ValueError("macd needs 1 <= fast < slow")
    fast_ema, slow_ema = ema(closes, fast), ema(closes, slow)
    offset = len(fast_ema) - len(slow_ema)
    lines = [f - s for f, s in zip(fast_ema[offset:], slow_ema, strict=True)] if slow_ema else []
    signals = ema(lines, signal)
    lines = lines[len(lines) - len(signals) :]
    return [(m, s, m - s) for m, s in zip(lines, signals, strict=True)]


def donchian(candles: Sequence[Candle], period: int) -> list[tuple[Decimal, Decimal]]:
    """(high tertinggi, low terendah) atas `period` candle yang berakhir di tiap titik."""
    _check_period(period)
    return [
        (
            max(c.high for c in candles[i - period : i]),
            min(c.low for c in candles[i - period : i]),
        )
        for i in range(period, len(candles) + 1)
    ]


def return_stdev(closes: Sequence[Decimal], period: int) -> list[Decimal]:
    """Simpangan baku populasi return sederhana atas `period` return terakhir di tiap titik.

    Harga non-positif ditolak: return tidak terdefinisi dan data seperti itu rusak (fail-closed).
    """
    _check_period(period)
    if any(v <= 0 for v in closes):
        raise ValueError("closes must be positive")
    returns = [b / a - 1 for a, b in pairwise(closes)]
    result: list[Decimal] = []
    for i in range(period, len(returns) + 1):
        window = returns[i - period : i]
        mean = sum(window, _ZERO) / period
        result.append((sum(((r - mean) ** 2 for r in window), _ZERO) / period).sqrt())
    return result


def vwap(candles: Sequence[Candle]) -> Decimal | None:
    volume = sum((c.volume for c in candles), _ZERO)
    if volume == 0:
        return None
    weighted = sum(((c.high + c.low + c.close) / 3 * c.volume for c in candles), _ZERO)
    return weighted / volume


def summarise(name: str, series: Sequence[Decimal], points: int = 5) -> dict[str, object]:
    """Ringkasan untuk hasil tool: nilai terakhir + beberapa titik, bukan seri penuh."""
    tail = [format(v.normalize(), "f") for v in series[-points:]]
    return {
        "indicator": name,
        "last": tail[-1] if tail else None,
        "points": tail,
        "count": len(series),
    }
