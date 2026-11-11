"""Kondisi pasar serupa untuk memori trade (FR-MEM-03), deterministik dan bisa dijelaskan.

Tanpa LLM, embedding, atau dependensi baru. Dari candle 1h yang **sudah tutup sebelum** sebuah
waktu (tanpa lookahead) dihitung empat bucket ordinal:

- `trend`: EMA20 vs EMA50 dan close terakhir (0 turun, 1 campuran, 2 naik);
- `rsi`: RSI14 dalam bucket <30, <45, <=55, <=70, >70 (0..4);
- `volatility`: persentil ATR14/close terakhir di antara 50 nilai terakhir (0 rendah..2 tinggi);
- `position`: letak close di rentang high/low 50 candle (0 dekat low, 1 tengah, 2 dekat high).

Jarak = jumlah selisih bucket. Trade lampau dengan jarak <= `MAX_DISTANCE` dari kondisi sekarang
ditampilkan bersama hasilnya (PnL, alasan keluar) sebagai konteks historis, bukan sinyal.
Fitur dihitung saat dibutuhkan dari cache candle, jadi tidak ada kolom journal baru.
"""

import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from taos.domain.types import Candle
from taos.journal.decimal_codec import from_db
from taos.marketdata.indicators import atr, ema, rsi
from taos.memory.store import plain_text

_log = logging.getLogger("taos.memory")
TIMEFRAME = "1h"  # sama dengan ATR R18 di runtime; candle ini paling mungkin ada di cache
WINDOW = 100
MIN_CANDLES = 65  # EMA50 dan 50 nilai ATR14
LOOKBACK = 50
MAX_DISTANCE = 1
MAX_MATCHES = 3
SCAN_TRADES = 40
_RSI_EDGES = (Decimal(30), Decimal(45), Decimal(55), Decimal(70))
_TREND = ("down", "mixed", "up")
_RSI = ("oversold (<30)", "weak (30-45)", "neutral (45-55)", "strong (55-70)", "overbought (>70)")
_VOL = ("low", "medium", "high")
_POSITION = ("near the 50-candle low", "mid-range", "near the 50-candle high")
_EXIT = {"protective_stop": "stop-loss", "take_profit": "take-profit", "entry": "reversed"}


@runtime_checkable
class CandleHistory(Protocol):
    def closed_candles(
        self, symbol: str, timeframe: str, end: datetime, count: int
    ) -> list[Candle]: ...


@dataclass(frozen=True)
class MarketFeatures:
    trend: int
    rsi: int
    volatility: int
    position: int

    def distance(self, other: "MarketFeatures") -> int:
        return (
            abs(self.trend - other.trend)
            + abs(self.rsi - other.rsi)
            + abs(self.volatility - other.volatility)
            + abs(self.position - other.position)
        )

    def describe(self) -> str:
        return (
            f"trend {_TREND[self.trend]}, RSI {_RSI[self.rsi]}, "
            f"volatility {_VOL[self.volatility]}, {_POSITION[self.position]}"
        )


def market_features(candles: Sequence[Candle]) -> MarketFeatures | None:
    if len(candles) < MIN_CANDLES:
        return None
    closes = [c.close for c in candles]
    return MarketFeatures(
        trend=_trend(closes),
        rsi=sum(1 for edge in _RSI_EDGES if _last_rsi(closes) > edge),
        volatility=_volatility(candles),
        position=_position(candles[-LOOKBACK:]),
    )


def _last_rsi(closes: list[Decimal]) -> Decimal:
    return rsi(closes, 14)[-1]


def _trend(closes: list[Decimal]) -> int:
    fast, slow, last = ema(closes, 20)[-1], ema(closes, 50)[-1], closes[-1]
    if fast > slow and last >= fast:
        return 2
    if fast < slow and last <= fast:
        return 0
    return 1


def _volatility(candles: Sequence[Candle]) -> int:
    series = atr(candles, 14)
    # atr[j] milik candle ke (j + 14): dinormalkan dengan close candle itu.
    offset = len(candles) - len(series)
    normalized = [v / candles[j + offset].close for j, v in enumerate(series)][-LOOKBACK:]
    last = normalized[-1]
    rank = Decimal(sum(1 for v in normalized if v < last)) / len(normalized)
    return 0 if rank < Decimal(1) / 3 else 1 if rank < Decimal(2) / 3 else 2


def _position(candles: Sequence[Candle]) -> int:
    high, low = max(c.high for c in candles), min(c.low for c in candles)
    if high == low:
        return 1
    where = (candles[-1].close - low) / (high - low)
    return 0 if where < Decimal("0.25") else 2 if where > Decimal("0.75") else 1


def features_at(history: CandleHistory, symbol: str, at: datetime) -> MarketFeatures | None:
    """Fitur dari candle yang tutup paling lambat `at`; cache yang gagal = tanpa fitur."""
    try:
        return market_features(history.closed_candles(symbol, TIMEFRAME, at, WINDOW))
    except Exception:
        _log.exception("candle history for %s unavailable; similarity skipped", symbol)
        return None


@dataclass(frozen=True)
class _Past:
    opened: datetime
    closed: str
    side: str
    pnl: Decimal
    exit: str
    features: MarketFeatures


def similar_block(
    conn: sqlite3.Connection, history: CandleHistory, symbol: str, now: Callable[[], datetime]
) -> str:
    current = features_at(history, symbol, now())
    if current is None:
        return ""
    past = [p for p in _closed_trades(conn, history, symbol) if current.distance(p.features)
            <= MAX_DISTANCE]  # fmt: skip
    if not past:
        return ""
    past.sort(key=lambda p: (current.distance(p.features), -p.opened.timestamp()))
    lines = [
        f"Past {symbol} trades entered in similar market conditions ({TIMEFRAME} candles; now: "
        f"{current.describe()}). Historical context, not a signal:"
    ]
    for p in past[:MAX_MATCHES]:
        match = "same conditions" if current.distance(p.features) == 0 else "one bucket off"
        lines.append(
            f"- {p.opened.isoformat(timespec='minutes')} {p.side} ({match}: "
            f"{p.features.describe()}): closed {p.closed}, PnL {p.pnl}, exit {p.exit}"
        )
    return "\n".join(lines)


def _closed_trades(conn: sqlite3.Connection, history: CandleHistory, symbol: str) -> list[_Past]:
    rows = conn.execute(
        "SELECT t.venue, t.opened_at, t.closed_at, t.realized_pnl, i.side"
        " FROM trades t JOIN orders o ON o.id = t.entry_order_id"
        " JOIN order_intents i ON i.id = o.intent_id"
        " WHERE t.symbol = ? AND t.closed_at IS NOT NULL ORDER BY t.opened_at DESC LIMIT ?",
        (symbol, SCAN_TRADES),
    ).fetchall()
    found: list[_Past] = []
    for venue, opened, closed, pnl, side in rows:
        opened_at = datetime.fromisoformat(str(opened))
        features = features_at(history, symbol, opened_at)
        if features is None:
            continue
        exit_reason = _exit_reason(conn, str(venue), symbol, str(opened), str(closed))
        found.append(_Past(opened_at, plain_text(str(closed))[:16], plain_text(str(side)),
                           from_db(pnl), exit_reason, features))  # fmt: skip
    return found


def _exit_reason(
    conn: sqlite3.Connection, venue: str, symbol: str, opened: str, closed: str
) -> str:
    """Peran order yang fill terakhirnya menutup trade (stop, take-profit, atau close siapa)."""
    row = conn.execute(
        "SELECT o.role, i.origin FROM fills f JOIN orders o ON o.id = f.order_id"
        " JOIN order_intents i ON i.id = o.intent_id"
        " WHERE i.venue = ? AND i.symbol = ? AND f.at > ? AND f.at <= ?"
        " ORDER BY f.at DESC LIMIT 1",
        (venue, symbol, opened, closed),
    ).fetchone()
    if row is None:
        return "unknown"
    role, origin = str(row[0]), str(row[1])
    return _EXIT.get(role, f"closed by {plain_text(origin)}")
