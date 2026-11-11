"""Cakupan riwayat per periode harness (F8): periode yang riwayatnya tidak lengkap dilewati.

Sebagian venue hanya menyimpan riwayat pendek (Hyperliquid ~5000 candle per interval, Indodax 1m
sekitar 9 hari). Jendela yang riwayatnya mulai di tengah periode akan memilih set dari sebagian
train saja, atau menilai test yang sebagian besar kosong: hasilnya menyesatkan. Periode seperti itu
dilewati dengan alasan dari catatan cakupan mesin backtest (`engine.missing_candle_notes`,
`engine.atr_gap_notes`), bukan dijalankan.

Lubang kecil (paling banyak 1% candle, mis. pemeliharaan bursa) tidak membuat periode dilewati;
catatan mesin tetap muncul di hasil run-nya.
"""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from taos.backtest.engine import atr_gap_notes, candle_coverage, missing_candle_notes
from taos.backtest.results import BacktestData

__all__ = ["INSUFFICIENT", "MIN_COVERAGE", "SHORT_HISTORY", "insufficient", "period_gaps"]

INSUFFICIENT = "insufficient history"
MIN_COVERAGE = Decimal("0.99")  # porsi candle periode yang wajib ada
SHORT_HISTORY = (
    "exchange history is shorter than the requested period or has holes (e.g. Hyperliquid keeps"
    " ~5000 candles per interval, Indodax 1m about 9 days); move --from later or use a longer"
    " timeframe"
)


def period_gaps(
    data: BacktestData,
    symbols: Sequence[str],
    timeframe: str,
    period: tuple[datetime, datetime],
) -> list[str]:
    """Alasan periode ini tidak layak dinilai; kosong = riwayat cukup."""
    gaps = atr_gap_notes(data, symbols, period[0])
    short = [
        symbol
        for symbol in symbols
        if _too_sparse(*candle_coverage(data, symbol, timeframe, period))
    ]
    if short:
        gaps.extend(missing_candle_notes(data, short, timeframe, period))
    return gaps


def _too_sparse(present: int, expected: int) -> bool:
    return Decimal(present) < Decimal(expected) * MIN_COVERAGE


def insufficient(gaps: Sequence[str]) -> str:
    """Alasan lewati periode; awalannya dikenali peringatan ringkasan cakupan."""
    return f"{INSUFFICIENT}: " + "; ".join(dict.fromkeys(gaps))
