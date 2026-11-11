"""Siklus candle 1h berskrip untuk test harness (sweep/walk-forward) di atas strategi tiny-breakout.

Setiap siklus dimulai dari harga datar `level`. `win_cycle` menembus ke atas lalu keluar lewat
sinyal di atas harga masuk (untung); `loss_cycle` menembus lalu jatuh menembus stop 10% (rugi).
Ukuran posisi (`sizing.pct`) memperbesar untung maupun rugi, sehingga parameter terbaik bergantung
pada periode yang dinilai: itulah yang dipakai untuk membuktikan seleksi tidak mengintip.
"""

from decimal import Decimal

from taos.backtest.results import BacktestData
from taos.domain.types import Candle
from tests.integration.backtest import scenario as sc

D = Decimal
_Q = D("0.0001")


def _bar(index: int, level: Decimal, *ohlc: str) -> Candle:
    o, h, low, c = (format((level * D(m)).quantize(_Q), "f") for m in ohlc)
    return sc.bar(index, o, h, low, c)


def level_bars(start: int, count: int, level: Decimal) -> list[Candle]:
    return [_bar(start + i, level, "1", "1.01", "0.99", "1") for i in range(count)]


def win_cycle(start: int, level: Decimal) -> tuple[list[Candle], Decimal]:
    """Masuk di open start+1 (1.03L); keluar sinyal di open start+5 (1.075L). 5 candle."""
    bars = [
        _bar(start, level, "1", "1.025", "0.995", "1.02"),
        _bar(start + 1, level, "1.03", "1.10", "1.03", "1.09"),
        _bar(start + 2, level, "1.09", "1.12", "1.085", "1.11"),
        _bar(start + 3, level, "1.11", "1.12", "1.09", "1.10"),
        _bar(start + 4, level, "1.10", "1.10", "1.07", "1.075"),
    ]
    return bars, (level * D("1.075")).quantize(_Q)


def loss_cycle(start: int, level: Decimal) -> tuple[list[Candle], Decimal]:
    """Masuk di open start+1 (1.03L); stop 10% (0.927L) tersentuh di start+2. 3 candle."""
    bars = [
        _bar(start, level, "1", "1.025", "0.995", "1.02"),
        _bar(start + 1, level, "1.03", "1.04", "1.01", "1.035"),
        _bar(start + 2, level, "1.03", "1.035", "0.90", "0.95"),
    ]
    return bars, (level * D("0.95")).quantize(_Q)


def script(plan: list[tuple[str, int]], *, total: int) -> list[Candle]:
    """Bangun riwayat dari daftar (jenis siklus, indeks mulai); celah diisi candle datar.

    Dimulai dengan warmup datar `sc.WARMUP` candle di level 100; berakhir di indeks `total`.
    """
    level = D(100)
    rows: list[Candle] = []
    cursor = 0
    for kind, start in plan:
        rows.extend(level_bars(cursor, start - cursor, level))
        bars, level = (win_cycle if kind == "win" else loss_cycle)(start, level)
        rows.extend(bars)
        cursor = start + len(bars)
    rows.extend(level_bars(cursor, total - cursor, level))
    return rows


def data(candles: list[Candle]) -> BacktestData:
    # Seri 1h strategi sekaligus seri ATR 1h (R18/R19), seperti `load_data` untuk timeframe 1h.
    return BacktestData({(sc.SYMBOL, "1h"): tuple(candles)}, {sc.SYMBOL: sc.RULES})
