"""Signifikansi live (Q1 §3, B64): apakah hasil paper/shadow/live strategi lebih baik dari acak?

Trade tertutup strategi dari `trades.db` diubah menjadi `SigTrade`:
- arah dari intent order entry (`buy` = long, `sell` = short);
- `ret = realized_pnl / notional entry` (notional dari fill order entry). `realized_pnl` OMS
  sudah bersih dari fee quote/base, jadi `ret` sudah setelah biaya;
- `cost` = fee fill MILIK trade itu per notional entry, dengan aturan nilai fee
  `eval.journal.fees`: fee dalam base asset dinilai di harga fill-nya. Milik trade (review M3) =
  fill order entry, order anaknya (`parent_order_id`, stop/TP), dan fill lain di venue+simbol
  selama trade terbuka yang intent-nya dari strategi yang sama atau tanpa strategi
  (operator/guardian menutup posisi). Ada fill strategi LAIN di jendela itu = atribusi ambigu
  (posisi per venue+simbol dipakai bersama): biaya tidak ditebak dan asumsi fee venue dipakai.
  Fee yang tidak bisa dinilai (aset lain, mis. BNB) atau tanpa fill sama sekali juga memakai
  asumsi fee venue profil; keduanya dicatat di `notes`.

Dua jendela: `all` (trade yang tutup sejak `since`, bawaan 180 hari) dan `recent` (30 trade
tertutup terakhir). Harga hanya dari cache (`eval.live_prices`), tidak pernah dari jaringan.
Hanya ukuran: tidak ada yang dijeda, diblokir, atau dipromosikan dari sini.
"""

import bisect
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from taos.config.loader import load_config
from taos.config.profile import profile_paths
from taos.config.schema import TaosConfig
from taos.eval.live_prices import CandleSource, PricesUnavailable, profile_candles
from taos.eval.significance import PriceSeries, Significance, SigTrade, default_seed, significance
from taos.eval.trials import count_trials
from taos.journal.decimal_codec import from_db
from taos.marketdata.exchanges import PAPER_FEE_BPS
from taos.marketdata.source import timeframe_delta
from taos.runtime import paper_fee_bps
from taos.skills.loader import load_strategies

__all__ = [
    "LIVE_RUNS",
    "RECENT_TRADES",
    "WINDOW_DAYS",
    "CacheKey",
    "LiveSignificance",
    "LiveTrade",
    "TradeSet",
    "cache_key",
    "compute",
    "evaluate",
    "last_closed_id",
    "load_trades",
    "venue_fees",
]

WINDOW_DAYS = 180
RECENT_TRADES = 30
LIVE_RUNS = 1000  # anggaran CPU tetap (spesifikasi §3.3)
MAX_TRADES = 5000  # batas bacaan journal; 180 hari strategi yang wajar jauh di bawahnya
DEFAULT_TIMEFRAME = "1h"
_BPS = Decimal(10_000)
_ZERO = Decimal(0)

_CLOSED = (
    "SELECT t.id, t.venue, t.symbol, t.opened_at, t.closed_at, t.realized_pnl, i.side, o.id,"
    " o.filled_qty, o.avg_price, t.strategy_id FROM trades t"
    " JOIN orders o ON o.id = t.entry_order_id"
    " JOIN order_intents i ON i.id = o.intent_id WHERE t.closed_at IS NOT NULL"
    " AND t.realized_pnl IS NOT NULL"  # review L4: baris rusak dilewati, tidak melempar
    " AND t.strategy_id IN (SELECT id FROM strategies WHERE name = ?)"
    " ORDER BY t.closed_at DESC, t.rowid DESC LIMIT ?"
)
_ENTRY_FILLS = "SELECT qty, price FROM fills WHERE order_id = ?"
# Fill order entry + fill di venue+simbol selama trade terbuka, dengan penanda kepemilikannya.
_LEGS = (
    "SELECT f.fee, f.fee_asset, f.price, o.id = :entry OR o.parent_order_id = :entry,"
    " i.strategy_id FROM fills f JOIN orders o ON o.id = f.order_id"
    " JOIN order_intents i ON i.id = o.intent_id"
    " WHERE o.id = :entry OR (f.venue = :venue AND i.symbol = :symbol"
    " AND f.at >= :opened AND f.at <= :closed)"
)


@dataclass(frozen=True)
class LiveTrade:
    id: str
    trade: SigTrade
    assumed_bps: Decimal | None = None  # bukan None: fee trade ini tidak bisa dinilai

    @property
    def assumed_cost(self) -> bool:
        return self.assumed_bps is not None


@dataclass(frozen=True)
class TradeSet:
    trades: tuple[LiveTrade, ...]  # urut waktu tutup, lama -> baru
    skipped: int = 0  # trade tanpa notional entry (tidak bisa dihitung return-nya)

    @property
    def last_id(self) -> str | None:
        return self.trades[-1].id if self.trades else None


@dataclass(frozen=True)
class LiveSignificance:
    all: Significance | None
    recent: Significance | None
    trials: int
    computed_at: datetime
    complete: bool = True  # False: sebagian harga tidak bisa dibaca (jangan di-cache lama)

    def to_dict(self) -> dict[str, object]:
        return {
            "all": None if self.all is None else self.all.to_dict(),
            "recent": None if self.recent is None else self.recent.to_dict(),
            "trials": self.trials,
            "computed_at": self.computed_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        }


# --- trade dari journal ----------------------------------------------------------------------


def load_trades(
    conn: sqlite3.Connection,
    strategy: str,
    *,
    fee_bps: Decimal,
    venue_bps: Mapping[str, Decimal] | None = None,
) -> TradeSet:
    """Trade tertutup strategi (semua versinya). `fee_bps` = asumsi fee per fill bila fee trade
    tidak bisa dinilai; `venue_bps` menimpanya per venue."""
    rows = conn.execute(_CLOSED, (strategy, MAX_TRADES)).fetchall()
    trades: list[LiveTrade] = []
    skipped = 0
    for row in reversed(rows):
        bps = (venue_bps or {}).get(str(row[1]), fee_bps)
        found = _trade(conn, row, bps)
        if found is None:
            skipped += 1
        else:
            trades.append(found)
    return TradeSet(tuple(trades), skipped)


_LAST_CLOSED = (
    "SELECT t.id FROM trades t WHERE t.closed_at IS NOT NULL"
    " AND t.strategy_id IN (SELECT id FROM strategies WHERE name = ?)"
    " ORDER BY t.closed_at DESC, t.rowid DESC LIMIT 1"
)


def last_closed_id(conn: sqlite3.Connection, strategy: str) -> str | None:
    """Id trade tertutup terakhir: kunci cache murah (trade baru = hasil baru)."""
    row = conn.execute(_LAST_CLOSED, (strategy,)).fetchone()
    return str(row[0]) if row else None


def _trade(conn: sqlite3.Connection, row: Sequence[object], bps: Decimal) -> LiveTrade | None:
    tid, venue, symbol, opened, closed, pnl, side, order_id, filled, avg, strategy_id = row
    notional = _entry_notional(conn, str(order_id), filled, avg)
    if notional <= 0:
        return None
    window = {"entry": str(order_id), "venue": str(venue), "symbol": str(symbol),
              "opened": str(opened), "closed": str(closed)}  # fmt: skip
    fees = _fees(conn, window, strategy_id)
    cost = bps * 2 / _BPS if fees is None else fees / notional
    trade = SigTrade(
        symbol=str(symbol), side="long" if side == "buy" else "short",
        entry_at=_utc(str(opened)), exit_at=_utc(str(closed)),
        ret=from_db(str(pnl)) / notional, cost=cost,
    )  # fmt: skip
    return LiveTrade(str(tid), trade, bps if fees is None else None)


def _entry_notional(
    conn: sqlite3.Connection, order_id: str, filled: object, avg: object
) -> Decimal:
    rows = conn.execute(_ENTRY_FILLS, (order_id,)).fetchall()
    if rows:
        return sum((from_db(str(q)) * from_db(str(p)) for q, p in rows), _ZERO)
    if filled is None or avg is None:
        return _ZERO
    return from_db(str(filled)) * from_db(str(avg))


def _fees(
    conn: sqlite3.Connection, window: Mapping[str, str], strategy_id: object
) -> Decimal | None:
    """Fee trade dalam quote, atau None (asumsi fee venue): tanpa fill, aset fee tak bernilai,
    atau ada fill strategi lain di jendela yang sama (atribusi ambigu, review M3)."""
    rows = conn.execute(_LEGS, window).fetchall()
    if not rows or any(not own and sid not in (None, strategy_id) for *_, own, sid in rows):
        return None
    base, _, rest = window["symbol"].partition("/")
    quote = rest.split(":", 1)[0]
    total = _ZERO
    for fee, asset, price, _own, _sid in rows:
        amount = from_db(str(fee))
        if asset == base:
            total += amount * from_db(str(price))
        elif asset == quote or amount == 0:
            total += amount
        else:
            return None  # aset fee lain tidak punya harga di sini
    return total


def _utc(text: str) -> datetime:
    found = datetime.fromisoformat(text)
    return (found if found.tzinfo else found.replace(tzinfo=UTC)).astimezone(UTC)


# --- dua jendela -----------------------------------------------------------------------------


def compute(  # noqa: PLR0913 - satu evaluasi: trade, harga, dan parameter jendela
    found: TradeSet,
    candles: CandleSource,
    *,
    strategy: str,
    timeframe: str,
    trials: int,
    now: datetime,
    since: datetime | None = None,
    runs: int = LIVE_RUNS,
    notes: Sequence[str] = (),
) -> LiveSignificance:
    trials = max(1, trials)
    if not found.trades:
        return LiveSignificance(None, None, trials, now)
    start = since if since is not None else now - timedelta(days=WINDOW_DAYS)
    every = [t for t in found.trades if t.trade.exit_at >= start]
    recent = list(found.trades[-RECENT_TRADES:])
    first = min(t.trade.entry_at for t in (*every, *recent))
    symbols = sorted({t.trade.symbol for t in found.trades})
    prices, price_notes = _prices(candles, symbols, timeframe, first, now)
    shared = (*notes, *price_notes)
    skipped = (f"{found.skipped} trades skipped (entry fills unknown)",) if found.skipped else ()
    window = _Window(strategy, trials, now, runs, prices)
    return LiveSignificance(
        all=window.measure(every, (*shared, *skipped)),
        recent=window.measure(recent, shared),
        trials=trials, computed_at=now, complete=not price_notes,
    )  # fmt: skip


def _prices(
    candles: CandleSource, symbols: Sequence[str], timeframe: str, first: datetime, now: datetime
) -> tuple[dict[str, PriceSeries], list[str]]:
    step = timeframe_delta(timeframe)
    epoch = datetime.fromtimestamp(0, tz=UTC)
    start = epoch + (first - epoch) // step * step  # candle yang memuat entry pertama
    prices: dict[str, PriceSeries] = {}
    notes: list[str] = []
    for symbol in symbols:
        try:
            rows = candles(symbol, timeframe, start, now)
        except PricesUnavailable as exc:
            notes.append(f"prices for {symbol} unavailable ({exc}); its trades are excluded")
            continue
        prices[symbol] = PriceSeries(tuple(at for at, _ in rows), tuple(c for _, c in rows))
    return prices, notes


@dataclass(frozen=True)
class _Window:
    strategy: str
    trials: int
    now: datetime
    runs: int
    prices: Mapping[str, PriceSeries]

    def measure(self, items: Sequence[LiveTrade], notes: Sequence[str]) -> Significance | None:
        if not items:
            return None
        trades = [t.trade for t in items]
        first = min(t.entry_at for t in trades)
        day = self.now.astimezone(UTC).date().isoformat()
        seed = default_seed(self.strategy, "live", first.isoformat(), day, len(trades))
        series = {s: _from(p, first) for s, p in self.prices.items()}
        found = significance(trades, series, runs=self.runs, seed=seed, trials=self.trials)
        extra = [*notes, *_assumed(items)]
        return replace(found, notes=(*found.notes, *extra)) if extra else found


def _from(series: PriceSeries, first: datetime) -> PriceSeries:
    """Hanya periode yang dinilai: dari candle yang memuat entry pertama jendela ini."""
    index = max(0, bisect.bisect_right(series.opened_at, first) - 1)
    return PriceSeries(series.opened_at[index:], series.close[index:])


def _assumed(items: Sequence[LiveTrade]) -> list[str]:
    rates = sorted({t.assumed_bps for t in items if t.assumed_bps is not None})
    if not rates:
        return []
    count = sum(1 for t in items if t.assumed_cost)
    shown = ", ".join(format(r.normalize(), "f") for r in rates)
    return [f"{count} trades use the assumed fee ({shown} bps per fill); their own fees could"
            " not be valued"]  # fmt: skip


# --- satu profil (CLI, daemon) ---------------------------------------------------------------


def venue_fees(config: TaosConfig) -> dict[str, Decimal]:
    """Asumsi fee taker per venue profil: sama dengan venue paper `taos run` (B50)."""
    return {name: paper_fee_bps(venue) for name, venue in config.venues.items()}


def evaluate(
    profile: str,
    strategy: str,
    *,
    now: datetime,
    since: datetime | None = None,
    prices_source: CandleSource | None = None,
) -> LiveSignificance:
    """Signifikansi satu strategi dari DB profil (semuanya dibuka hanya-baca)."""
    paths = profile_paths(profile)
    config = load_config(paths.config)
    timeframe, notes = _timeframe(paths.skills, strategy)
    conn = sqlite3.connect(f"{paths.trades_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        found = load_trades(conn, strategy, fee_bps=PAPER_FEE_BPS, venue_bps=venue_fees(config))
    finally:
        conn.close()
    trials, trial_note = read_trials(paths.state_db, strategy)
    notes = [*notes, *([trial_note] if trial_note else [])]
    if prices_source is not None:
        return compute(found, prices_source, strategy=strategy, timeframe=timeframe,
                       trials=trials, now=now, since=since, notes=notes)  # fmt: skip
    with profile_candles(paths) as candles:
        return compute(found, candles, strategy=strategy, timeframe=timeframe, trials=trials,
                       now=now, since=since, notes=notes)  # fmt: skip


type CacheKey = tuple[str, str, str | None, int, str]


def cache_key(profile: str, strategy: str, *, now: datetime) -> CacheKey:
    """(akar profil, strategi, trade tertutup terakhir, percobaan, hari UTC): murah dibaca, dan
    berubah tepat saat hasil `evaluate(..., since=None)` bisa berubah (sama dengan dashboard)."""
    paths = profile_paths(profile)
    conn = sqlite3.connect(f"{paths.trades_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        last = last_closed_id(conn, strategy)
    finally:
        conn.close()
    trials, _ = read_trials(paths.state_db, strategy)
    return (str(paths.root), strategy, last, trials, now.astimezone(UTC).date().isoformat())


def _timeframe(skills: Path, strategy: str) -> tuple[str, list[str]]:
    report = load_strategies(skills)
    found = next((s for s in report.strategies if s.spec.name == strategy), None)
    if found is None:
        note = f"strategy files not found; {DEFAULT_TIMEFRAME} candles used"
        return DEFAULT_TIMEFRAME, [note]
    return found.spec.timeframe, []


def read_trials(path: Path, strategy: str) -> tuple[int, str | None]:
    """Jumlah percobaan dari registri (state.db hanya-baca); tidak terbaca = 1 dengan catatan."""
    if not path.is_file():
        return 1, None
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return count_trials(conn, strategy), None
        finally:
            conn.close()
    except sqlite3.Error:
        return 1, "trial registry not readable; p is not adjusted for configurations tried"
