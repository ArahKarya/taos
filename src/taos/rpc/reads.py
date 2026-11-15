"""Metode RPC baca-saja untuk dashboard (U1, B58): quote feed, candle dari cache daemon, dan
cincin aktivitas (Monitor Live).

Keduanya tanpa I/O jaringan: `market` menyalin quote terakhir yang sudah dipegang feed, `candles`
hanya membaca `market.duckdb` (candle TERTUTUP yang sudah diambil daemon untuk strategi/ATR).
Dashboard tidak pernah membuat daemon meminta data ke bursa.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

from taos.datahub.errors import DataHubError
from taos.datahub.names import from_ms, hub_root, step_ms, to_ms
from taos.datahub.store import HubStore
from taos.domain.types import Candle, PriceQuote
from taos.marketdata.source import TIMEFRAMES, timeframe_delta
from taos.obs.activity import MAX_LIMIT as MAX_ACTIVITY
from taos.obs.activity import code, recorder
from taos.runtime import TradingRuntime

MAX_CANDLES = 1000
CACHE_LOCK_TIMEOUT_S = 1  # detik
DEFAULT_CANDLES = 200
_MAX_SYMBOL = 64
# Review L1: tidak ada candle sebelum epoch; batas bawah ini juga menjaga `end - step*(limit+1)`
# jauh dari `datetime.min` (OverflowError).
EARLIEST_END = datetime(1970, 1, 1, tzinfo=UTC)


def _plain(value: Decimal) -> Decimal:
    # DuckDB DECIMAL(38,18) mengembalikan 18 nol di belakang; nilainya sama, teksnya ringkas.
    return value.normalize() if value != 0 else Decimal(0)


def _quote(q: PriceQuote) -> dict[str, object]:
    return {
        "symbol": q.symbol, "bid": q.bid, "ask": q.ask, "last": q.last,
        "source_ts": q.source_ts, "received_ts": q.received_ts,
    }  # fmt: skip


def market(runtime: TradingRuntime) -> dict[str, object]:
    return {
        "venue": runtime.venue.name,
        "transport": {
            "agent": runtime.feed.transport(),
            "guardian": runtime.guardian_feed.transport(),
        },
        "quotes": [_quote(q) for q in runtime.feed.quotes()],
    }


def _text_param(params: dict[str, object], name: str) -> str:
    value = params.get(name)
    if not isinstance(value, str) or not value or len(value) > _MAX_SYMBOL:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _limit(params: dict[str, object]) -> int:
    value = params.get("limit", DEFAULT_CANDLES)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_CANDLES:
        raise ValueError(f"limit must be an integer 1..{MAX_CANDLES}")
    return value


def _end(params: dict[str, object], now: datetime) -> datetime:
    """`end` opsional (Q1, B64): halaman lebih lama dari cache, tidak pernah melewati sekarang."""
    value = params.get("end")
    if value is None:
        return now
    try:
        found = (
            datetime.fromisoformat(value) if isinstance(value, str) and len(value) <= 64 else None
        )
    except ValueError:
        found = None
    if found is None or found.tzinfo is None:
        raise ValueError("end must be an ISO time with a timezone")
    try:
        utc = found.astimezone(UTC)
    except OverflowError:  # tahun 1 / 9999 dengan offset: di luar rentang datetime
        utc = EARLIEST_END if found.year < now.year else now
    return max(EARLIEST_END, min(now, utc))


def candles(
    runtime: TradingRuntime, params: dict[str, object], clock: Callable[[], datetime]
) -> dict[str, object]:
    symbol = _text_param(params, "symbol")
    timeframe = _text_param(params, "timeframe")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    limit = _limit(params)
    venue = runtime.market.source_venue
    if params.get("venue") is not None:
        venue = _text_param(params, "venue")
    if runtime.cache is None:
        raise ValueError("candle cache is not available in this daemon")
    step = timeframe_delta(timeframe)
    end = _end(params, clock().astimezone(UTC))
    try:
        rows = runtime.cache.candles(
            venue, symbol, timeframe, end - step * (limit + 1), end,
            lock_timeout_s=CACHE_LOCK_TIMEOUT_S,
        )  # fmt: skip
    except TimeoutError:
        raise ValueError("candle cache busy; try again") from None
    closed = [c for c in rows if c.closed and c.open_time + step <= end]
    real = _is_mainnet(runtime.market)
    merged, origin = _with_hub(venue, symbol, timeframe, closed, (end, limit), real_market=real)
    return {
        "venue": venue,
        "symbol": symbol,
        "timeframe": timeframe,
        "source": origin,
        "candles": [_candle(c) for c in merged[-limit:]],
    }


MAINNET_URLS = frozenset({"https://data-api.binance.vision", "https://api.binance.com"})


def _is_mainnet(market: object) -> bool:
    """Cache daemon berasal dari pasar nyata hanya bila sumbernya mainnet publik Binance."""
    url = getattr(market, "source_base_url", None)
    return isinstance(url, str) and url.rstrip("/") in MAINNET_URLS


def _with_hub(  # noqa: PLR0913 - rentang + jenis pasar
    venue: str,
    symbol: str,
    timeframe: str,
    cached: list[Candle],
    window: tuple[datetime, int],
    *,
    real_market: bool,
) -> tuple[list[Candle], str]:
    """Cache kurang dari `limit`: lengkapi dari Data Hub (parquet lokal, TANPA jaringan).

    Satu seri TIDAK PERNAH mencampur testnet dan mainnet: hub = pasar nyata, jadi hanya digabung
    bila cache daemon juga dari mainnet. Sumber testnet/tak dikenal: cache saja bila ada isinya;
    bila cache kosong, seluruh seri dari hub (berlabel `hub`). Cache menang atas hub untuk candle
    yang sama; hub gagal/rusak = cache saja."""
    end, limit = window
    if len(cached) >= limit or (cached and not real_market):
        return cached, "cache"
    step = timeframe_delta(timeframe)
    try:
        # open + step <= end  <=>  open < end - step + 1ms: hanya candle yang sudah tertutup.
        rows = HubStore(hub_root()).read_rows(
            venue,
            symbol,
            timeframe,
            to_ms(end - step * (limit + 1)),
            to_ms(end) - step_ms(timeframe) + 1,
        )
    except DataHubError:
        return cached, "cache"
    if not rows:
        return cached, "cache"
    found = {
        (at := from_ms(r.open_ms)): Candle(venue, symbol, timeframe, at, r.open, r.high, r.low,
                                           r.close, r.volume)
        for r in rows
    }  # fmt: skip
    found.update((c.open_time, c) for c in cached)  # `cached` kosong bila bukan pasar nyata
    return [found[t] for t in sorted(found)], "cache+hub" if cached else "hub"


def _candle(c: Candle) -> dict[str, object]:
    return {
        "open_time": c.open_time, "open": _plain(c.open), "high": _plain(c.high),
        "low": _plain(c.low), "close": _plain(c.close), "volume": _plain(c.volume),
    }  # fmt: skip


def activity(params: dict[str, object]) -> dict[str, object]:
    """Monitor Live: potongan cincin aktivitas proses ini (memori saja, tanpa I/O).

    `after` = seq terakhir yang sudah dipegang pembaca; `boot` = boot pembaca itu (lain = reset).
    """
    after = params.get("after")
    if after is not None and (isinstance(after, bool) or not isinstance(after, int) or after < 0):
        raise ValueError("after must be a non-negative integer")
    limit = params.get("limit", 100)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ACTIVITY:
        raise ValueError(f"limit must be an integer 1..{MAX_ACTIVITY}")
    boot = params.get("boot")
    if boot is not None and code(boot) is None:
        raise ValueError("boot must be a short code")
    return recorder().snapshot(after=after, limit=limit, boot=cast("str | None", boot))
