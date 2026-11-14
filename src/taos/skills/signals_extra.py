"""Evaluasi sinyal bollinger_reversion, donchian_breakout, macd_cross atas candle TERTUTUP.

Kontrak sama dengan `library`: event masuk bernilai `long` (bullish) atau `flat` (bearish; di spot
berarti keluar, di perps dengan `sides` yang mengizinkan berarti buka short). Keluar posisi yang
sedang dipegang memakai KEADAAN (`long_exit` / `short_exit`), bukan hanya event, supaya exit yang
gagal sementara dicoba lagi di jadwal berikutnya (review silang #48). Data kurang = tidak ada
sinyal dan tidak ada alasan keluar (fail-closed untuk masuk).
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from taos.domain.types import Candle
from taos.marketdata import indicators as ind
from taos.skills.schema_extra import BollingerReversion, DonchianBreakout, MacdCross

ExtraSignal = BollingerReversion | DonchianBreakout | MacdCross
EXTRA_TYPES = (BollingerReversion, DonchianBreakout, MacdCross)
Event = tuple[Literal["long", "flat"] | None, str]


def event(spec: ExtraSignal, candles: Sequence[Candle]) -> Event:
    """Event masuk pada candle tertutup terakhir."""
    if isinstance(spec, BollingerReversion):
        return _bollinger_event(spec, candles)
    if isinstance(spec, DonchianBreakout):
        return _donchian_event(spec, candles)
    return _macd_event(spec, candles)


def long_exit(spec: ExtraSignal, candles: Sequence[Candle]) -> str | None:
    """Alasan menutup long: kondisi keluar yang MASIH berlaku."""
    if isinstance(spec, BollingerReversion):
        return _bollinger_exit(spec, candles, long=True)
    if isinstance(spec, DonchianBreakout):
        return _donchian_exit(spec, candles, long=True)
    return _macd_exit(spec, candles, long=True)


def short_exit(spec: ExtraSignal, candles: Sequence[Candle]) -> str | None:
    """Cermin `long_exit` untuk menutup short."""
    if isinstance(spec, BollingerReversion):
        return _bollinger_exit(spec, candles, long=False)
    if isinstance(spec, DonchianBreakout):
        return _donchian_exit(spec, candles, long=False)
    return _macd_exit(spec, candles, long=False)


def _fmt(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.0001")).normalize(), "f")


# --- bollinger ------------------------------------------------------------------------------


def _bands(spec: BollingerReversion, candles: Sequence[Candle]) -> list[tuple[Decimal, ...]]:
    return list(ind.bollinger([c.close for c in candles], spec.period, spec.std_mult))


def _bollinger_event(spec: BollingerReversion, candles: Sequence[Candle]) -> Event:
    bands = _bands(spec, candles)
    if len(bands) < 2:  # dua titik untuk mendeteksi persilangan
        return None, "not enough candles for bollinger_reversion"
    (_, up0, low0), (_, up1, low1) = bands[-2], bands[-1]
    before, close = candles[-2].close, candles[-1].close
    label = f"BB{spec.period} close {_fmt(close)}"
    if before >= low0 and close < low1:
        return "long", f"{label} crossed below lower band {_fmt(low1)}"
    if before <= up0 and close > up1:
        return "flat", f"{label} crossed above upper band {_fmt(up1)}"
    return None, f"{label} inside bands"


def _bollinger_exit(
    spec: BollingerReversion, candles: Sequence[Candle], *, long: bool
) -> str | None:
    bands = _bands(spec, candles)
    if not bands:
        return None
    middle, upper, lower = bands[-1]
    close = candles[-1].close
    if long:
        level, name = (middle, "middle") if spec.exit == "middle" else (upper, "upper")
        return f"close at/above {name} band" if close >= level else None
    level, name = (middle, "middle") if spec.exit == "middle" else (lower, "lower")
    return f"close at/below {name} band" if close <= level else None


# --- donchian -------------------------------------------------------------------------------


def _channel(candles: Sequence[Candle], lookback: int) -> tuple[Decimal, Decimal] | None:
    """Kanal `lookback` candle SEBELUM candle terakhir (tanpa candle sinyal itu sendiri)."""
    if len(candles) < lookback + 1:
        return None
    return ind.donchian(candles[:-1], lookback)[-1]


def _donchian_event(spec: DonchianBreakout, candles: Sequence[Candle]) -> Event:
    channel = _channel(candles, spec.entry_lookback)
    if channel is None:
        return None, "not enough candles for donchian_breakout"
    high, low = channel
    close = candles[-1].close
    if close > high:
        return "long", f"close {_fmt(close)} > {spec.entry_lookback}-bar high"
    if close < low:
        return "flat", f"close {_fmt(close)} < {spec.entry_lookback}-bar low"
    return None, f"close inside {spec.entry_lookback}-bar channel"


def _donchian_exit(spec: DonchianBreakout, candles: Sequence[Candle], *, long: bool) -> str | None:
    channel = _channel(candles, spec.exit_lookback)
    if channel is None:
        return None
    high, low = channel
    close = candles[-1].close
    if long and close < low:
        return f"close below {spec.exit_lookback}-bar low"
    if not long and close > high:
        return f"close above {spec.exit_lookback}-bar high"
    return None


# --- macd -----------------------------------------------------------------------------------


def _macd_event(spec: MacdCross, candles: Sequence[Candle]) -> Event:
    series = ind.macd([c.close for c in candles], spec.fast, spec.slow, spec.signal)
    if len(series) < 2:
        return None, "not enough candles for macd_cross"
    (m0, s0, _), (m1, s1, _) = series[-2], series[-1]
    label = f"MACD={_fmt(m1)} signal={_fmt(s1)}"
    guarded = spec.zero_filter == "with_trend"
    if m0 <= s0 and m1 > s1:
        if guarded and m1 <= 0:
            return None, f"{label}: crossed up below zero line (filtered)"
        return "long", f"{label}: crossed up"
    if m0 >= s0 and m1 < s1:
        if guarded and m1 >= 0:
            return None, f"{label}: crossed down above zero line (filtered)"
        return "flat", f"{label}: crossed down"
    return None, label


def _macd_exit(spec: MacdCross, candles: Sequence[Candle], *, long: bool) -> str | None:
    series = ind.macd([c.close for c in candles], spec.fast, spec.slow, spec.signal)
    if not series:
        return None
    line, signal, _ = series[-1]
    if long and line < signal:
        return "MACD below signal"
    if not long and line > signal:
        return "MACD above signal"
    return None
