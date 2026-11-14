"""Sizing `vol_target`: notional diskalakan agar volatilitas per candle = `target_pct` ekuitas.

notional_% = min(target_pct x 100 / vol_%, max_pct), dengan vol_% = volatilitas per candle dalam %
harga masuk. Fungsi ini hanya MENGUSULKAN qty: runner masih memotongnya ke `max_order_pct` profil,
dan Risk Engine (R8, R19, dst.) memutuskan terakhir. Tidak ada jalur untuk menaikkan batas risiko.
"""

from collections.abc import Sequence
from decimal import Decimal

from taos.domain.types import Candle
from taos.marketdata import indicators as ind
from taos.skills.schema_extra import VolTarget

_HUNDRED = Decimal(100)


def vol_target_qty(
    spec: VolTarget, *, equity: Decimal, entry: Decimal, candles: Sequence[Candle]
) -> Decimal:
    """Qty base asset sebelum pembulatan lot. ValueError bila data kurang atau volatilitas nol
    (ukuran tak terbatas bukan ukuran): strategi melewatkan trade itu (fail-closed)."""
    vol_pct = _volatility_pct(spec, entry, candles)
    notional_pct = min(spec.target_pct * _HUNDRED / vol_pct, spec.max_pct)
    return equity * notional_pct / _HUNDRED / entry


def _volatility_pct(spec: VolTarget, entry: Decimal, candles: Sequence[Candle]) -> Decimal:
    if spec.method == "atr":
        series = ind.atr(candles, spec.period)
        value = series[-1] / entry if series else None
    else:
        stdevs = ind.return_stdev([c.close for c in candles], spec.period)
        value = stdevs[-1] if stdevs else None
    if value is None:
        raise ValueError("not enough candles for vol_target sizing")
    if value <= 0:
        raise ValueError("zero volatility: vol_target sizing is undefined")
    return value * _HUNDRED
