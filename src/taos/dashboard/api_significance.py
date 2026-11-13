"""`GET /profiles/{p}/strategies/{name}/significance` (Q1 §3.3, B64): edge vs entry acak.

Dihitung di proses dashboard dari DB hanya-baca: `trades.db` (koneksi `mode=ro` konteks), registri
percobaan di `state.db` (`open_db`), dan candle dari `market.duckdb` hanya-baca. Saat daemon
memegang cache itu, candle diminta lewat RPC `candles` daemon (juga hanya cache); dashboard tidak
pernah meminta data ke bursa. Hasil di-cache per (profil, strategi, trade tertutup terakhir,
percobaan, hari UTC): hari ikut di kunci karena seed dan jendela 180 hari bergantung pada hari.
Hasil yang harganya tidak terbaca tidak di-cache. Paling banyak satu perhitungan berjalan
sekaligus (anggaran CPU, runs tetap 1000).
"""

import threading
from collections import OrderedDict
from collections.abc import Mapping
from datetime import UTC
from typing import TYPE_CHECKING, Any

from taos.dashboard.api_journal import Result
from taos.dashboard.api_strategy import find_strategy
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.daemon import DaemonReader, DaemonReadError
from taos.eval.live_prices import (
    CandleSource,
    DuckCandles,
    Fetch,
    FirstAvailable,
    PricesUnavailable,
    RpcCandles,
)
from taos.eval.live_significance import (
    LiveSignificance,
    compute,
    last_closed_id,
    load_trades,
    venue_fees,
)
from taos.eval.trials import count_trials
from taos.marketdata.exchanges import PAPER_FEE_BPS

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

CACHE_MAX = 64
CANDLE_TTL_S = 60  # halaman candle lama tidak berubah; satu evaluasi = beberapa halaman

type Key = tuple[str, str, str | None, int, str]
_cache: OrderedDict[Key, LiveSignificance] = OrderedDict()
_cache_lock = threading.Lock()
_compute_lock = threading.Lock()


def significance(ctx: ProfileContext, app: "DashboardApp", name: str) -> Result:
    strategy = find_strategy(ctx, name)
    trials = _trials(ctx, name)
    key: Key = (str(ctx.paths.root), name, last_closed_id(ctx.conn, name), trials,
                ctx.now.astimezone(UTC).date().isoformat())  # fmt: skip
    found = _cached(key)
    if found is None:
        with _compute_lock:  # permintaan serentak menunggu lalu memakai hasil yang sama
            found = _cached(key)
            if found is None:
                found = _compute(ctx, app.daemon, name, strategy.spec.timeframe, trials)
                if found.complete:
                    _store(key, found)
    return found.to_dict(), {}


def _trials(ctx: ProfileContext, name: str) -> int:
    if not ctx.paths.state_db.is_file():
        return 1
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        return count_trials(conn, name)


def _compute(
    ctx: ProfileContext, reader: DaemonReader, name: str, timeframe: str, trials: int
) -> LiveSignificance:
    trades = load_trades(ctx.conn, name, fee_bps=PAPER_FEE_BPS, venue_bps=venue_fees(ctx.config))
    duck = DuckCandles(ctx.paths.market_db, same_process_writer=False)
    try:
        source: CandleSource = FirstAvailable((duck, RpcCandles(_daemon_fetch(ctx, reader))))
        return compute(trades, source, strategy=name, timeframe=timeframe, trials=trials,
                       now=ctx.now)  # fmt: skip
    finally:
        duck.close()


def _daemon_fetch(ctx: ProfileContext, reader: DaemonReader) -> Fetch:
    def fetch(params: dict[str, object]) -> Mapping[str, Any]:
        try:
            return reader.read(ctx.paths, "candles", params, ttl_s=CANDLE_TTL_S)
        except DaemonReadError as exc:
            raise PricesUnavailable(f"daemon candles unavailable: {exc}") from None

    return fetch


def _cached(key: Key) -> LiveSignificance | None:
    with _cache_lock:
        found = _cache.get(key)
        if found is not None:
            _cache.move_to_end(key)
        return found


def _store(key: Key, value: LiveSignificance) -> None:
    with _cache_lock:
        _cache[key] = value
        _cache.move_to_end(key)
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
