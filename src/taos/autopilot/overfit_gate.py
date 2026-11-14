"""Gerbang overfitting untuk aktivasi autopilot: kode deterministik, bukan prompt.

Di profil UANG SUNGGUHAN gerbang MEMBLOKIR (`Rejected`); di paper/testnet ia ADVISORI: aktivasi
lolos, tetapi kode dan angkanya masuk ke bukti LLM dan jurnal keputusan. Ambang adalah konstanta
modul: tidak ada tool, field usulan, atau config yang mengubahnya, dan `dev_mode` tidak berpengaruh.
Mengubah ambang = mengubah kode lewat review.

Bukti = blok `overfit` dari backtest atas teks strategi yang PERSIS akan diaktifkan (sha256 sama).
Pemilihan bukti ada di `autopilot.gather.overfit_facts`: di uang sungguhan hanya walk-forward
(out-of-sample) dengan jendela >= `MIN_WINDOW_DAYS`, dan yang TERBURUK dari `LAST_K` terakhir yang
menentukan; jumlah jendela backtest berbeda untuk sha yang sama menambah jumlah percobaan DSR
(`redeflated_probability`), supaya mengulang backtest di jendela lain sampai lolos tidak gratis.
Angka dibaca ketat (`parse_overfit`): bool, NaN, notasi ilmiah, atau di luar rentang = tidak ada.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

from taos.eval.deflated_sharpe import redeflate

__all__ = [
    "LAST_K",
    "MAX_AGE",
    "MAX_MC_P95_DRAWDOWN_PCT",
    "MIN_DSR_PROBABILITY",
    "MIN_TRADES",
    "MIN_WINDOW_DAYS",
    "OverfitFacts",
    "check",
    "evidence_block",
    "parse_overfit",
    "redeflated_probability",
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
# Sama dengan umur bukti walk-forward untuk uang sungguhan (`evidence.EVIDENCE_MAX_AGE`).
MAX_AGE = timedelta(days=30)
# Uang sungguhan: jendela walk-forward minimum dan jumlah job terakhir yang diagregat (terburuk).
MIN_WINDOW_DAYS = 90
LAST_K = 3
_MAX_COUNT = 10**6
_DECIMAL = re.compile(r"-?[0-9]{1,6}(\.[0-9]{1,8})?")
_MAX_BPS = Decimal(10_000)


@dataclass(frozen=True)
class OverfitFacts:
    trades: int  # observasi DSR (trade tertutup bernotional > 0), bukan jumlah mentah
    dsr_probability: Decimal | None
    mc_p95_drawdown_pct: Decimal | None
    fee_bps: Decimal | None = None
    slippage_bps: Decimal | None = None
    finished_at: datetime | None = None


def thresholds() -> dict[str, object]:
    """Ambang untuk bukti LLM (hanya baca): agar usulan tidak membuang giliran."""
    return {
        "min_trades": MIN_TRADES,
        "min_dsr_probability": format(MIN_DSR_PROBABILITY, "f"),
        "max_mc_p95_drawdown_pct": format(MAX_MC_P95_DRAWDOWN_PCT, "f"),
        "max_age_days": MAX_AGE.days,
        "real_money_min_window_days": MIN_WINDOW_DAYS,
    }


def check(  # noqa: PLR0911 - satu kode penolakan per cabang
    found: OverfitFacts | None, *, now: datetime, min_fee_bps: Decimal, min_slippage_bps: Decimal
) -> tuple[str, str] | None:
    """(kode, rincian) bila gagal; None bila lolos. Angka hilang = gagal (fail-closed)."""
    if found is None:
        return ("overfit_unchecked", "no qualifying backtest of this exact strategy text with an"
                " overfit check; run a backtest first")  # fmt: skip
    if found.finished_at is None or now - found.finished_at > MAX_AGE:
        return ("overfit_stale", f"the latest backtest is older than {MAX_AGE.days} days or has"
                " no finish time")  # fmt: skip
    if (found.fee_bps is None or found.fee_bps < min_fee_bps
            or found.slippage_bps is None or found.slippage_bps < min_slippage_bps):  # fmt: skip
        return ("overfit_costs_low", f"backtest fee/slippage ({found.fee_bps}/"
                f"{found.slippage_bps} bps) is below the profile's {min_fee_bps}/"
                f"{min_slippage_bps} bps")  # fmt: skip
    if found.trades < MIN_TRADES:
        return ("insufficient_trades", f"{found.trades} trades in the backtest; at least"
                f" {MIN_TRADES} needed")  # fmt: skip
    dsr = found.dsr_probability
    if dsr is None or dsr < MIN_DSR_PROBABILITY:
        return ("overfit_dsr_low", f"deflated Sharpe probability {dsr} is below"
                f" {MIN_DSR_PROBABILITY}")  # fmt: skip
    drawdown = found.mc_p95_drawdown_pct
    if drawdown is None or drawdown > MAX_MC_P95_DRAWDOWN_PCT:
        return ("overfit_drawdown_high", f"Monte Carlo p95 max drawdown {drawdown}% exceeds"
                f" {MAX_MC_P95_DRAWDOWN_PCT}%")  # fmt: skip
    return None


def evidence_block(
    found: OverfitFacts | None, *, blocking: bool, now: datetime, min_fee_bps: Decimal,
    min_slippage_bps: Decimal,
) -> dict[str, object]:  # fmt: skip
    """Vonis gerbang per strategi untuk bukti LLM: kode (atau `pass`) + angka, tanpa teks bebas."""
    failed = check(found, now=now, min_fee_bps=min_fee_bps, min_slippage_bps=min_slippage_bps)
    out: dict[str, object] = {"verdict": "pass" if failed is None else failed[0],
                              "blocking": blocking}  # fmt: skip
    if found is not None:
        out.update({
            "trades": found.trades,
            "dsr_probability": None if found.dsr_probability is None
            else format(found.dsr_probability, "f"),
            "mc_p95_drawdown_pct": None if found.mc_p95_drawdown_pct is None
            else format(found.mc_p95_drawdown_pct, "f"),
        })  # fmt: skip
    return out


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_COUNT:
        return None
    return value


def _decimal(value: object, low: Decimal, high: Decimal) -> Decimal | None:
    """Hanya teks desimal polos dalam [low, high]; bool/int/float/notasi ilmiah/NaN = None."""
    if not isinstance(value, str) or not _DECIMAL.fullmatch(value):
        return None
    number = Decimal(value)
    return number if low <= number <= high else None


def _field(block: object, key: str) -> object:
    return cast("Mapping[str, object]", block).get(key) if isinstance(block, dict) else None


def parse_overfit(block: object) -> OverfitFacts | None:
    """Blok `overfit` dari JSON hasil backtest; bentuk tak dikenal/`error` = tidak ada bukti."""
    if not isinstance(_field(block, "trades"), int) or _field(block, "error") is not None:
        return None
    raw = _count(_field(block, "trades"))
    if raw is None:
        return None
    dsr, mc = _field(block, "dsr"), _field(block, "monte_carlo")
    observed = _count(_field(dsr, "observations"))
    return OverfitFacts(
        raw if observed is None else observed,
        _decimal(_field(dsr, "probability"), Decimal(0), Decimal(1)),
        _decimal(_field(mc, "drawdown_p95_pct"), Decimal(0), Decimal(100)),
        _decimal(_field(block, "fee_bps"), Decimal(0), _MAX_BPS),
        _decimal(_field(block, "slippage_bps"), Decimal(0), _MAX_BPS),
    )  # fmt: skip


def redeflated_probability(block: object, extra_trials: int) -> Decimal | None:
    """DSR dihitung ulang dengan `extra_trials` percobaan tambahan (jendela backtest lain untuk
    teks yang sama). None bila blok tak membawa masukan DSR yang lengkap."""
    dsr = _field(block, "dsr")
    nums = {k: _decimal(_field(dsr, k), Decimal(-1000), Decimal(1000))
            for k in ("sharpe", "skewness", "kurtosis", "variance")}  # fmt: skip
    base = _field(dsr, "trials")
    observed = _count(_field(dsr, "observations"))
    if (any(v is None for v in nums.values()) or observed is None
            or isinstance(base, bool) or not isinstance(base, int) or base < 1):  # fmt: skip
        return None
    value = redeflate(
        sharpe=float(cast("Decimal", nums["sharpe"])), observations=observed,
        skewness=float(cast("Decimal", nums["skewness"])),
        kurtosis=float(cast("Decimal", nums["kurtosis"])),
        variance=float(cast("Decimal", nums["variance"])), trials=base + max(0, extra_trials),
    )  # fmt: skip
    return Decimal(f"{min(1.0, max(0.0, value)):.6f}")
