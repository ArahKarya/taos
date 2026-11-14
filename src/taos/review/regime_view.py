"""Bacaan regime pasar per simbol allowlist (hanya baca), memakai modul regime deterministik.

Candle diambil lewat `MarketReader.candles` yang sama dengan jalur strategi (`LiveMarket`); modul
ini tidak punya logika ambil data sendiri. Hasil gabungan (`evaluate_regime`) menentukan sisi
yang boleh dibuka; label tren dan struktur diturunkan dari evaluasi komponen yang sama, jadi
tidak ada rumus regime kedua. Data gagal = tidak ada sisi (fail-closed) dengan kode `no_data`.
"""

import logging
import time
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any, Protocol

from taos.domain.types import Candle
from taos.marketdata import indicators as ind
from taos.marketdata.source import TIMEFRAMES
from taos.review.render import fit_text
from taos.skills.regime import efficiency_ratio, evaluate_regime, volatility_rank
from taos.skills.schema import Regime

_log = logging.getLogger("taos.review")
CANDLE_LIMIT = 250
TREND_EMA = 50
ATR_PERIOD = 14
VOL_LOOKBACK = 100
ER_PERIOD = 14
RSI_PERIOD = 14
_PLACES = Decimal("1e-8")
_ZERO = Decimal(0)
# Gerbang gabungan = persis tiga komponen regime strategi; volatilitas hanya informasi (0..100).
_FULL = Regime(type="regime", trend_ema=TREND_EMA, vol_lookback=VOL_LOOKBACK, er_period=ER_PERIOD)
_TREND_ONLY = Regime(type="regime", trend_ema=TREND_EMA)
_ER_ONLY = Regime(type="regime", er_period=ER_PERIOD)


class MarketReader(Protocol):
    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]: ...


def _num(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.quantize(_PLACES).normalize(), "f")


def read_regimes(  # noqa: PLR0913 - keyword-only konfigurasi pembacaan
    market: MarketReader,
    symbols: Sequence[str],
    timeframe: str,
    *,
    short_capable: bool,
    deadline_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    rows_out: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Baca tiap simbol berurutan. Setelah `deadline_s` (dari awal) simbol sisa = `no_data`,
    tanpa mengambil candle lagi; `rows_out` diisi langsung agar pemanggil di thread lain bisa
    mengambil hasil sebagian bila tenggat kerasnya habis lebih dulu."""
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    rows = rows_out if rows_out is not None else []
    cutoff = None if deadline_s is None else clock() + deadline_s
    for symbol in symbols:
        late = cutoff is not None and clock() >= cutoff
        rows.append(_empty(symbol, "no_data") if late else _row(market, symbol, timeframe))
    return regime_payload(rows, symbols, timeframe, short_capable=short_capable)


def regime_payload(
    rows: Sequence[dict[str, Any]], symbols: Sequence[str], timeframe: str, *, short_capable: bool
) -> dict[str, Any]:
    """Bentuk jawaban; simbol yang belum punya baris diisi `no_data` (fail-closed)."""
    done = {r["symbol"]: r for r in rows}
    return {
        "timeframe": timeframe,
        "short_capable": short_capable,
        "spec": {
            "trend_ema": TREND_EMA,
            "atr_period": ATR_PERIOD,
            "vol_lookback": VOL_LOOKBACK,
            "er_period": ER_PERIOD,
            "er_min": _num(_FULL.er_min),
            "rsi_period": RSI_PERIOD,
        },
        "symbols": [done.get(s) or _empty(s, "no_data") for s in symbols],
    }


def _row(market: MarketReader, symbol: str, timeframe: str) -> dict[str, Any]:
    try:
        raw = market.candles(symbol, timeframe, CANDLE_LIMIT)
    except ValueError as exc:
        _log.warning("regime read: candles for %s unavailable: %s", symbol, exc)
        return _empty(symbol, "no_data")
    closed = [c for c in raw if c.closed]
    if not closed:
        return _empty(symbol, "no_data")
    return _reading(symbol, closed)


def _empty(symbol: str, error: str) -> dict[str, Any]:
    return {
        "symbol": symbol, "ok": False, "error": error, "allowed": [], "rationale": None,
        "trend": None, "structure": None, "close": None, "rsi": None, "atr": None,
        "atr_pct": None, "atr_rank": None, "er": None,
    }  # fmt: skip


def _reading(symbol: str, candles: list[Candle]) -> dict[str, Any]:
    closes = [c.close for c in candles]
    close = closes[-1]
    full = evaluate_regime(_FULL, candles)
    trend_sides = evaluate_regime(_TREND_ONLY, candles).allowed
    structure = evaluate_regime(_ER_ONLY, candles).allowed
    rsi = ind.rsi(closes, RSI_PERIOD)
    atr = ind.atr(candles, ATR_PERIOD)
    er = efficiency_ratio(closes[-ER_PERIOD - 1 :]) if len(closes) > ER_PERIOD else None
    rank = volatility_rank(atr[-VOL_LOOKBACK:]) if len(atr) >= VOL_LOOKBACK else None
    last_atr = atr[-1] if atr else None
    return {
        "symbol": symbol,
        "ok": True,
        "error": None,
        "allowed": sorted(full.allowed),
        "rationale": full.rationale,
        "trend": _trend_label(trend_sides),
        "structure": "trend" if structure else "range",
        "close": _num(close),
        "rsi": _num(rsi[-1]) if rsi else None,
        "atr": _num(last_atr),
        "atr_pct": _num(last_atr * 100 / close) if last_atr is not None and close > _ZERO else None,
        "atr_rank": _num(rank),
        "er": _num(er),
    }


def _trend_label(sides: frozenset[str]) -> str:
    if sides == frozenset({"long"}):
        return "up"
    if sides == frozenset({"short"}):
        return "down"
    return "mixed"


# --- teks Telegram --------------------------------------------------------------------------

_TREND = {"up": "naik", "down": "turun", "mixed": "campuran"}
_STRUCTURE = {"trend": "trending", "range": "range"}


def regime_text(data: dict[str, Any]) -> str:
    rows = data["symbols"]
    if not rows:
        return "Regime pasar: allowlist kosong, tidak ada simbol untuk dibaca."
    lines = [f"Regime pasar (timeframe {data['timeframe']}, candle tertutup)"]
    if not data["short_capable"]:  # di atas: tidak boleh ikut terpotong
        lines.append("Catatan: venue spot, sisi short tidak pernah dibuka.")
    for row in rows:
        lines.extend(_row_lines(row))
    return fit_text("\n".join(lines))


def _row_lines(row: dict[str, Any]) -> list[str]:
    if not row["ok"]:
        return [f"{row['symbol']}: data tidak tersedia, semua sisi diblokir"]
    allowed = ", ".join(row["allowed"])
    verdict = f"boleh: {allowed}" if row["allowed"] else "diblokir (tak ada sisi)"
    return [
        f"{row['symbol']} {row['close']} | {verdict}",
        f"  tren {_TREND.get(row['trend'], '-')} | {_STRUCTURE.get(row['structure'], '-')}"
        f" | RSI {_cut(row['rsi'], 1)} | ATR {_cut(row['atr'], 4)} ({_cut(row['atr_pct'], 2)}%)"
        f" | ER {_cut(row['er'], 2)}",
        f"  {row['rationale']}",
    ]


def _cut(value: str | None, places: int) -> str:
    if value is None:
        return "-"
    return format(Decimal(value).quantize(Decimal(1).scaleb(-places)), "f")
