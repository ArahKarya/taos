"""Monte Carlo resampling trade tertutup: seberapa buruk urutan keberuntungan yang masih mungkin?

Bootstrap dengan pengembalian: tiap run menarik N trade (N = jumlah trade asli) dari PnL trade
yang ada, menyusun kurva ekuitas aditif dari ekuitas awal, lalu mencatat max drawdown dan return
akhir. Pengocokan murni tidak mengubah return akhir, jadi tidak cukup untuk pita return.

Batasan: bootstrap i.i.d. membuang urutan asli (autokorelasi, klaster rugi), jadi pita drawdown
condong optimis untuk strategi yang rugi beruntun. Baca sebagai batas bawah risiko.

Deterministik: `random.Random(seed)` milik sendiri. CPU dibatasi untuk Raspberry Pi: jumlah run
diturunkan agar `runs * trades <= MAX_DRAWS` (lantai `MIN_RUNS`).
"""

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

__all__ = ["DEFAULT_RUNS", "MAX_DRAWS", "MIN_RUNS", "MonteCarlo", "resample"]

DEFAULT_RUNS = 1000
MIN_RUNS = 100
MAX_DRAWS = 2_000_000
_CENT = Decimal("0.01")
_BASIS = Decimal("0.0001")
_HUNDRED = 100.0


@dataclass(frozen=True)
class MonteCarlo:
    runs: int
    trades: int
    seed: int
    drawdown_p5_pct: Decimal  # drawdown positif (kerugian puncak-ke-lembah) dalam % dari puncak
    drawdown_p50_pct: Decimal
    drawdown_p95_pct: Decimal  # sisi buruk: 95% run drawdown-nya tidak lebih dalam dari ini
    return_p5_pct: Decimal  # sisi buruk return akhir
    return_p50_pct: Decimal
    return_p95_pct: Decimal
    prob_loss: Decimal  # fraksi run dengan return akhir < 0 (0..1)

    def to_dict(self) -> dict[str, object]:
        def s(value: Decimal) -> str:
            return format(value, "f")

        return {
            "runs": self.runs,
            "trades": self.trades,
            # Seed 64-bit > 2^53: sebagai angka JSON, JavaScript membulatkannya (sama seperti Q1).
            "seed": str(self.seed),
            "drawdown_p5_pct": s(self.drawdown_p5_pct),
            "drawdown_p50_pct": s(self.drawdown_p50_pct),
            "drawdown_p95_pct": s(self.drawdown_p95_pct),
            "return_p5_pct": s(self.return_p5_pct),
            "return_p50_pct": s(self.return_p50_pct),
            "return_p95_pct": s(self.return_p95_pct),
            "prob_loss_pct": s((self.prob_loss * 100).quantize(_CENT)),
        }


def bounded_runs(requested: int, trades: int) -> int:
    return max(MIN_RUNS, min(requested, MAX_DRAWS // max(1, trades)))


def resample(
    pnl: Sequence[Decimal], start_equity: Decimal, *, runs: int = DEFAULT_RUNS, seed: int
) -> MonteCarlo:
    if not pnl:
        raise ValueError("Monte Carlo needs at least one closed trade")
    if start_equity <= 0:
        raise ValueError("start equity must be positive")
    values = [float(p) for p in pnl]
    start = float(start_equity)
    n = len(values)
    total = bounded_runs(runs, n)
    rng = random.Random(seed)  # noqa: S311 - simulasi statistik, bukan kriptografi
    drawdowns: list[float] = []
    finals: list[float] = []
    for _ in range(total):
        drawdown, final = _path(rng.choices(values, k=n), start)
        drawdowns.append(drawdown)
        finals.append(final)
    drawdowns.sort()
    finals.sort()
    losses = sum(1 for f in finals if f < 0)
    return MonteCarlo(
        runs=total, trades=n, seed=seed,
        drawdown_p5_pct=_q(_rank(drawdowns, 0.05)), drawdown_p50_pct=_q(_rank(drawdowns, 0.5)),
        drawdown_p95_pct=_q(_rank(drawdowns, 0.95)),
        return_p5_pct=_q(_rank(finals, 0.05)), return_p50_pct=_q(_rank(finals, 0.5)),
        return_p95_pct=_q(_rank(finals, 0.95)),
        prob_loss=(Decimal(losses) / Decimal(total)).quantize(_BASIS),
    )  # fmt: skip


def _path(draws: Sequence[float], start: float) -> tuple[float, float]:
    """(max drawdown %, return akhir %) satu kurva ekuitas aditif."""
    equity = peak = start
    worst = 0.0
    for pnl in draws:
        equity += pnl
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak * _HUNDRED if peak > 0 else _HUNDRED)
    return worst, (equity - start) / start * _HUNDRED


def _rank(sorted_values: Sequence[float], q: float) -> float:
    """Persentil nearest-rank: nilai ke-ceil(q*n) pada urutan naik."""
    index = max(0, min(len(sorted_values) - 1, math.ceil(q * len(sorted_values)) - 1))
    return sorted_values[index]


def _q(value: float) -> Decimal:
    return Decimal(repr(value)).quantize(_CENT)
