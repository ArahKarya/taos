"""Journal + cache candle uji untuk signifikansi live (Q1 §3, B64): trade tertutup dengan fill.

Harga close bergantian 100/105 per jam: entry di candle genap (100) lalu keluar satu candle kemudian
(105) adalah timing sempurna; entry acak rata-rata ~0. Waktu entry/exit di menit ke-59 candle-nya.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.config.profile import ProfilePaths, init_profile
from taos.domain.types import Candle
from taos.journal import db
from taos.marketdata.cache import MarketCache

D = Decimal
NOW = datetime(2026, 11, 11, 5, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
SYMBOL = "BTC/USDT"
FEE_RATE = D("0.001")
SKILL = """---
name: momentum
description: test
version: 1.0.0
status: active
created_by: operator
decision_mode: {mode}
signals:
  - {{ type: ema_cross, fast: 12, slow: 26 }}
stop: {{ type: atr_stop, period: 14, mult: 2 }}
sizing: {{ type: risk_per_trade, pct: 0.5 }}
symbols: [BTC/USDT]
timeframe: 1h
schedule: "*/15 * * * *"
---
# Momentum
"""


def make_sig_profile(name: str = "demo", *, mode: str = "script") -> ProfilePaths:
    """Profil paper dengan strategi `momentum` (1h, BTC/USDT)."""
    paths = init_profile(name).paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    write_skill(paths, mode=mode)
    return paths


def write_skill(paths: ProfilePaths, *, mode: str = "script") -> None:
    folder = paths.skills / "momentum"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(SKILL.format(mode=mode), encoding="utf-8")


@dataclass(frozen=True)
class SeedTrade:
    index: int  # candle entry
    hold: int = 1
    side: str = "buy"
    fee_asset: str = "USDT"  # USDT (quote), BTC (base), BNB (tidak bisa dinilai)
    fills: bool = True  # False: order entry tanpa baris fill (notional dari avg_price)


def alternating(n: int) -> list[Decimal]:
    return [D(100) if i % 2 == 0 else D(105) for i in range(n)]


def start_for(n: int) -> datetime:
    """Candle pertama sehingga n candle semuanya sudah tutup pada NOW."""
    return NOW - HOUR * n


def seed_candles(
    paths: ProfilePaths, closes: Sequence[Decimal], *, start: datetime, venue: str = "binance"
) -> None:
    cache = MarketCache.open(paths.market_db)
    try:
        cache.upsert(
            Candle(venue, SYMBOL, "1h", start + HOUR * i, c, c, c, c, D(1), True)
            for i, c in enumerate(closes)
        )
    finally:
        cache.close()


def _fee(trade: SeedTrade, price: Decimal, qty: Decimal) -> tuple[Decimal, Decimal]:
    """(fee tercatat dalam asetnya, nilainya dalam quote yang masuk PnL)."""
    if trade.fee_asset == "BTC":
        return qty * FEE_RATE, qty * FEE_RATE * price
    if trade.fee_asset == "BNB":
        return D("0.0002"), D(0)
    return price * qty * FEE_RATE, price * qty * FEE_RATE


def _leg(  # noqa: PLR0913, PLR0917 - satu order + fill uji
    conn: object,
    strategy_id: str,
    side: str,
    role: str,
    price: Decimal,
    fee: tuple[Decimal, str],
    at: datetime,
    *,
    fill: bool = True,
) -> str:
    intent, order = uuid.uuid4().hex, uuid.uuid4().hex
    execute = conn.execute  # type: ignore[attr-defined]
    execute(
        "INSERT INTO order_intents (id, strategy_id, venue, symbol, side, type, qty, origin,"
        " session_id, message_id, created_at) VALUES (?, ?, 'paper', ?, ?, 'market', '1',"
        " 'agent', 's', 'm', ?)",
        (intent, strategy_id, SYMBOL, side, at.isoformat()),
    )
    execute(
        "INSERT INTO orders (id, intent_id, role, client_order_id, status, qty, filled_qty,"
        " net_qty, avg_price, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'FILLED', '1', '1', '1', ?, ?, ?)",
        (order, intent, role, "c-" + order, str(price), at.isoformat(), at.isoformat()),
    )
    if fill:
        execute(
            "INSERT INTO fills (id, order_id, venue, venue_fill_id, qty, price, fee, fee_asset,"
            " at) VALUES (?, ?, 'paper', ?, '1', ?, ?, ?, ?)",
            (uuid.uuid4().hex, order, uuid.uuid4().hex, str(price), str(fee[0]), fee[1],
             at.isoformat()),
        )  # fmt: skip
    return order


def _strategy(conn: object, name: str) -> str:
    sid = f"st-{name}"
    conn.execute(  # type: ignore[attr-defined]
        "INSERT OR IGNORE INTO strategies VALUES (?, ?, '1.0.0', 'active', 0, 'operator', ?)",
        (sid, name, NOW.isoformat()),
    )
    return sid


def seed_trades(
    paths: ProfilePaths,
    closes: Sequence[Decimal],
    trades: Sequence[SeedTrade],
    *,
    start: datetime,
    strategy: str = "momentum",
) -> list[str]:
    conn = db.open_database(paths.trades_db, "trades")
    ids: list[str] = []
    try:
        with db.transaction(conn):
            sid = _strategy(conn, strategy)
            for trade in trades:
                ids.append(_one(conn, sid, closes, trade, start))
    finally:
        conn.close()
    return ids


def _one(
    conn: object, sid: str, closes: Sequence[Decimal], trade: SeedTrade, start: datetime
) -> str:
    entry_at = start + HOUR * trade.index + timedelta(minutes=59)
    exit_at = entry_at + HOUR * trade.hold
    entry, exit_ = closes[trade.index], closes[trade.index + trade.hold]
    qty = D(1)
    fee_in, quote_in = _fee(trade, entry, qty)
    fee_out, quote_out = _fee(trade, exit_, qty)
    move = (exit_ - entry) * qty if trade.side == "buy" else (entry - exit_) * qty
    pnl = move - quote_in - quote_out
    other = "sell" if trade.side == "buy" else "buy"
    order = _leg(conn, sid, trade.side, "entry", entry, (fee_in, trade.fee_asset), entry_at,
                 fill=trade.fills)  # fmt: skip
    _leg(conn, sid, other, "close", exit_, (fee_out, trade.fee_asset), exit_at)
    trade_id = uuid.uuid4().hex
    conn.execute(  # type: ignore[attr-defined]
        "INSERT INTO trades (id, venue, symbol, strategy_id, entry_order_id, opened_at, closed_at,"
        " realized_at_open, realized_pnl) VALUES (?, 'paper', ?, ?, ?, ?, ?, '0', ?)",
        (trade_id, SYMBOL, sid, order, entry_at.isoformat(), exit_at.isoformat(), str(pnl)),
    )
    return trade_id


def spaced(count: int, *, every: int = 4, offset: int = 0, side: str = "buy") -> list[SeedTrade]:
    """`count` trade satu candle, tiap `every` candle (jeda > lama tahan: episode terpisah)."""
    return [SeedTrade(offset + i * every, side=side) for i in range(count)]
