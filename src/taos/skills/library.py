"""Pustaka sinyal, stop, dan sizing bawaan (F2-8). Fungsi murni atas candle TERTUTUP.

Sinyal menghasilkan event `long` (bullish), `flat` (bearish), atau None. Runner menerjemahkannya
menjadi aksi: di spot `long` = masuk, `flat` = keluar; di perps dengan `sides` yang mengizinkan
short, `flat` saat tidak memegang posisi = buka short (F6, B36). Arah `short` hanya dipakai
runner sebagai aksi buka short.
Keputusan hanya memakai candle yang sudah tertutup, sehingga backtest dan paper melihat data
yang sama (FR-SKL-06).

Filter (`regime`, `event` berperan filter; B52) tidak punya arah: mereka hanya mempersempit
`allowed`, himpunan sisi yang boleh DIBUKA. Keluar tidak pernah diblokir filter.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from taos.domain.types import Candle
from taos.marketdata import indicators as ind
from taos.skills import signals_extra
from taos.skills.regime import BOTH, NONE, evaluate_regime
from taos.skills.schema import (
    AnySignal,
    AtrStop,
    Breakout,
    EmaCross,
    EventSignal,
    FixedPct,
    PctStop,
    Regime,
    RiskPerTrade,
    RsiReversion,
    Side,
    VolTarget,
)
from taos.skills.signals_extra import EXTRA_TYPES
from taos.skills.sizing_vol import vol_target_qty

__all__ = ["BOTH", "Direction", "Side", "SignalOutcome"]

Direction = Literal["long", "flat", "short"]
_HUNDRED = Decimal(100)


@dataclass(frozen=True)
class SignalOutcome:
    direction: Direction | None
    rationale: str
    allowed: frozenset[Side] = BOTH  # sisi yang boleh dibuka (filter mempersempitnya)
    filter: bool = False  # filter tidak ikut "semua pemicu setuju"


def evaluate_signal(
    spec: AnySignal, candles: Sequence[Candle], funding: Decimal | None = None
) -> SignalOutcome:
    """`funding` hanya dibaca filter `regime` (perps); sinyal lain mengabaikannya."""
    if isinstance(spec, EmaCross):
        return _ema_cross(spec, candles)
    if isinstance(spec, RsiReversion):
        return _rsi_reversion(spec, candles)
    if isinstance(spec, Breakout):
        return _breakout(spec, candles)
    if isinstance(spec, EXTRA_TYPES):
        direction, rationale = signals_extra.event(spec, candles)
        return SignalOutcome(direction, rationale)
    if isinstance(spec, Regime):
        reading = evaluate_regime(spec, candles, funding)
        return SignalOutcome(None, reading.rationale, reading.allowed, filter=True)
    # Event butuh penyedia di runner; tanpanya sumber nonaktif dan tidak ada sisi (fail-closed).
    return inactive_event(spec, "event source not available")


def inactive_event(spec: EventSignal, reason: str) -> SignalOutcome:
    del spec  # semua event hanya konfirmasi (B52, diperbarui), apa pun perannya
    return SignalOutcome(None, f"event inactive: {reason}", NONE, filter=True)


def combine(outcomes: Sequence[SignalOutcome]) -> SignalOutcome:
    """Masuk hanya jika SEMUA pemicu setuju long; satu pemicu flat cukup untuk keluar.

    Filter tidak memilih arah; sisi yang boleh dibuka = irisan `allowed` semua hasil.
    """
    reasons = "; ".join(o.rationale for o in outcomes if o.rationale)
    allowed = BOTH
    for outcome in outcomes:
        allowed &= outcome.allowed
    triggers = [o for o in outcomes if not o.filter]
    if any(o.direction == "flat" for o in triggers):
        return SignalOutcome("flat", reasons, allowed)
    if triggers and all(o.direction == "long" for o in triggers):
        return SignalOutcome("long", reasons, allowed)
    return SignalOutcome(None, reasons, allowed)


def exit_holds(spec: AnySignal, candles: Sequence[Candle]) -> str | None:
    """Kondisi keluar yang MASIH berlaku (bukan hanya di candle persilangan).

    Masuk memakai event agar tidak membeli di tengah tren; keluar memakai keadaan agar exit yang
    gagal sementara dicoba lagi di jadwal berikutnya (review silang #48).
    """
    if isinstance(spec, (Regime, EventSignal)):
        return None  # filter dan event tidak pernah menahan atau memaksa keluar
    closes = [c.close for c in candles]
    if isinstance(spec, EmaCross):
        fast, slow = ind.ema(closes, spec.fast), ind.ema(closes, spec.slow)
        return f"EMA{spec.fast} below EMA{spec.slow}" if slow and fast[-1] < slow[-1] else None
    if isinstance(spec, RsiReversion):
        series = ind.rsi(closes, spec.period)
        return (
            f"RSI{spec.period} above {_fmt(spec.high)}"
            if series and series[-1] > spec.high
            else None
        )
    if isinstance(spec, EXTRA_TYPES):
        return signals_extra.long_exit(spec, candles)
    if len(candles) < spec.lookback + 1:
        return None
    low = min(c.low for c in candles[-spec.lookback - 1 : -1])
    return f"close below {spec.lookback}-bar low" if candles[-1].close < low else None


def bullish_holds(spec: AnySignal, candles: Sequence[Candle]) -> str | None:
    """Cermin `exit_holds` untuk menutup short: kondisi bullish yang MASIH berlaku (F6)."""
    if isinstance(spec, (Regime, EventSignal)):
        return None
    closes = [c.close for c in candles]
    if isinstance(spec, EmaCross):
        fast, slow = ind.ema(closes, spec.fast), ind.ema(closes, spec.slow)
        return f"EMA{spec.fast} above EMA{spec.slow}" if slow and fast[-1] > slow[-1] else None
    if isinstance(spec, RsiReversion):
        series = ind.rsi(closes, spec.period)
        return (
            f"RSI{spec.period} below {_fmt(spec.low)}" if series and series[-1] < spec.low else None
        )
    if isinstance(spec, EXTRA_TYPES):
        return signals_extra.short_exit(spec, candles)
    if len(candles) < spec.lookback + 1:
        return None
    high = max(c.high for c in candles[-spec.lookback - 1 : -1])
    return f"close above {spec.lookback}-bar high" if candles[-1].close > high else None


def _ema_cross(spec: EmaCross, candles: Sequence[Candle]) -> SignalOutcome:
    closes = [c.close for c in candles]
    fast, slow = ind.ema(closes, spec.fast), ind.ema(closes, spec.slow)
    if len(slow) < 2:  # dua titik untuk mendeteksi persilangan
        return SignalOutcome(None, "not enough candles for ema_cross")
    before, now = (fast[-2], slow[-2]), (fast[-1], slow[-1])
    label = f"EMA{spec.fast}={_fmt(now[0])} EMA{spec.slow}={_fmt(now[1])}"
    if before[0] <= before[1] and now[0] > now[1]:
        return SignalOutcome("long", f"{label}: crossed up")
    if before[0] >= before[1] and now[0] < now[1]:
        return SignalOutcome("flat", f"{label}: crossed down")
    return SignalOutcome(None, label)


def _rsi_reversion(spec: RsiReversion, candles: Sequence[Candle]) -> SignalOutcome:
    series = ind.rsi([c.close for c in candles], spec.period)
    if not series:
        return SignalOutcome(None, "not enough candles for rsi_reversion")
    value = series[-1]
    label = f"RSI{spec.period}={_fmt(value)}"
    if value < spec.low:
        return SignalOutcome("long", f"{label} < {_fmt(spec.low)}")
    if value > spec.high:
        return SignalOutcome("flat", f"{label} > {_fmt(spec.high)}")
    return SignalOutcome(None, label)


def _breakout(spec: Breakout, candles: Sequence[Candle]) -> SignalOutcome:
    if len(candles) < spec.lookback + 1:
        return SignalOutcome(None, "not enough candles for breakout")
    window, last = candles[-spec.lookback - 1 : -1], candles[-1]
    high = max(c.high for c in window)
    low = min(c.low for c in window)
    if last.close > high:
        return SignalOutcome("long", f"close {_fmt(last.close)} > {spec.lookback}-bar high")
    if last.close < low:
        return SignalOutcome("flat", f"close {_fmt(last.close)} < {spec.lookback}-bar low")
    return SignalOutcome(None, f"close inside {spec.lookback}-bar range")


def stop_price(
    spec: AtrStop | PctStop, entry: Decimal, candles: Sequence[Candle], side: Side = "long"
) -> Decimal:
    """Harga stop: di bawah entry untuk long, di atas untuk short (B36). ValueError jika data
    tidak cukup (fail-closed)."""
    sign = Decimal(-1) if side == "long" else Decimal(1)
    if isinstance(spec, PctStop):
        return entry * (1 + sign * spec.pct / _HUNDRED)
    series = ind.atr(candles, spec.period)
    if not series:
        raise ValueError("not enough candles for atr_stop")
    stop = entry + sign * series[-1] * spec.mult
    if stop <= 0:
        raise ValueError("atr_stop is below zero; widen nothing, skip the trade")
    return stop


def position_size(  # noqa: PLR0913 - semua keyword-only
    spec: RiskPerTrade | FixedPct | VolTarget,
    *,
    equity: Decimal,
    entry: Decimal,
    stop: Decimal,
    side: Side = "long",
    candles: Sequence[Candle] = (),
) -> Decimal:
    """Qty base asset sebelum pembulatan lot. Risk Engine tetap memeriksa R8/R19.

    `candles` (tertutup) hanya dibaca oleh `vol_target`."""
    if isinstance(spec, VolTarget):
        return vol_target_qty(spec, equity=equity, entry=entry, candles=candles)
    if isinstance(spec, FixedPct):
        return equity * spec.pct / _HUNDRED / entry
    distance = entry - stop if side == "long" else stop - entry
    if distance <= 0:
        raise ValueError(f"stop must be {'below' if side == 'long' else 'above'} entry "
                         f"for a {side} position")  # fmt: skip
    return equity * spec.pct / _HUNDRED / distance


def _fmt(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.0001")).normalize(), "f")
