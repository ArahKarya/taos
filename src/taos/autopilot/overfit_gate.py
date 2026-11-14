"""Gerbang overfitting untuk aktivasi autopilot: kode deterministik, bukan prompt.

Ambang adalah konstanta modul: tidak ada tool, field usulan, atau config yang mengubahnya, dan
`dev_mode` (yang hanya membuang kuota/cooldown) tidak melewati gerbang ini. Mengubah ambang =
mengubah kode lewat review. Bukti = blok `overfit` dari backtest TERBARU atas teks strategi yang
PERSIS akan diaktifkan (sha256 sama); tanpa bukti, atau terlalu sedikit trade, gerbang tertutup.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import cast

__all__ = [
    "MAX_MC_P95_DRAWDOWN_PCT",
    "MIN_DSR_PROBABILITY",
    "MIN_TRADES",
    "OverfitFacts",
    "check",
    "parse_overfit",
    "thresholds",
]

# 95% = konvensi kepercayaan satu-sisi; DSR di bawahnya berarti Sharpe masih bisa kebetulan
# dari sekian percobaan.
MIN_DSR_PROBABILITY = Decimal("0.95")
# p95 max drawdown hasil resampling trade. Batas kasar anti-strategi liar; batas risiko live
# yang sebenarnya tetap dijaga Risk Engine (R-limit), bukan gerbang ini.
MAX_MC_P95_DRAWDOWN_PCT = Decimal(25)
# Skewness/kurtosis dan Sharpe per trade tidak bermakna di bawah ~30 sampel (aturan praktis CLT).
MIN_TRADES = 30


@dataclass(frozen=True)
class OverfitFacts:
    trades: int
    dsr_probability: Decimal | None
    mc_p95_drawdown_pct: Decimal | None


def thresholds() -> dict[str, object]:
    """Ambang untuk bukti LLM (hanya baca): agar usulan tidak membuang giliran."""
    return {"min_trades": MIN_TRADES, "min_dsr_probability": format(MIN_DSR_PROBABILITY, "f"),
            "max_mc_p95_drawdown_pct": format(MAX_MC_P95_DRAWDOWN_PCT, "f")}  # fmt: skip


def check(found: OverfitFacts | None) -> tuple[str, str] | None:
    """(kode, rincian) bila ditolak; None bila lolos. Fail-closed: angka hilang = ditolak."""
    if found is None:
        return ("overfit_unchecked", "no backtest of this exact strategy text with an overfit"
                " check; run a backtest first")  # fmt: skip
    if found.trades < MIN_TRADES:
        return ("insufficient_trades", f"{found.trades} closed trades in the latest backtest;"
                f" at least {MIN_TRADES} needed")  # fmt: skip
    dsr = found.dsr_probability
    if dsr is None or dsr < MIN_DSR_PROBABILITY:
        return ("overfit_dsr_low", f"deflated Sharpe probability {dsr} is below"
                f" {MIN_DSR_PROBABILITY}")  # fmt: skip
    drawdown = found.mc_p95_drawdown_pct
    if drawdown is None or drawdown > MAX_MC_P95_DRAWDOWN_PCT:
        return ("overfit_drawdown_high", f"Monte Carlo p95 max drawdown {drawdown}% exceeds"
                f" {MAX_MC_P95_DRAWDOWN_PCT}%")  # fmt: skip
    return None


def parse_overfit(block: object) -> OverfitFacts | None:
    """Blok `overfit` dari JSON hasil backtest; bentuk tak dikenal = None (tidak ada bukti)."""
    if not isinstance(block, dict):
        return None
    data = cast("Mapping[str, object]", block)
    trades = data.get("trades")
    if isinstance(trades, bool) or not isinstance(trades, int):
        return None
    return OverfitFacts(trades, _number(data.get("dsr"), "probability"),
                        _number(data.get("monte_carlo"), "drawdown_p95_pct"))  # fmt: skip


def _number(block: object, key: str) -> Decimal | None:
    if not isinstance(block, dict):
        return None
    raw = cast("Mapping[str, object]", block).get(key)
    if not isinstance(raw, str | int):
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None
