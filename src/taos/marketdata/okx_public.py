"""Data pasar spot OKX dari REST publik v5 (B50, paper/shadow). Tanpa kunci.

Envelope `{code, msg, data}`; `code` "0" berarti sukses, 50011 berarti terlalu sering (diulang).
Simbol TAOS `BTC/USDT` menjadi `instId` `BTC-USDT`.

- Candle OKX membawa tanda `confirm` ("1" = tutup) dan urut terbaru dulu. `market/candles`
  memberi maks 300 baris terbaru; yang lebih lama dari `market/history-candles` (maks 100 per
  permintaan), dipaginasi dengan `after` (lebih lama dari ts) dan `before` (lebih baru dari ts).
- Bar harian memakai `1Dutc`: `1D` OKX sejajar zona UTC+8, sedangkan cache TAOS sejajar UTC.
- Aturan pasar: tick = `tickSz`, lot = `lotSz`, qty minimum = `minSz`. OKX tidak menerbitkan
  notional minimum spot, jadi 0: batasnya sudah tercakup `minSz`.
- Batas resmi data publik: 20 permintaan / 2 detik per IP (ticker, instruments,
  history-candles; books dan candles 40 / 2 detik). Pembatas klien: jeda 0,2 detik (<= 5/detik).
"""

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

import httpx

from taos.domain.types import Candle, MarketRules, OrderBook, PriceQuote
from taos.llm.retry import RetryPolicy
from taos.marketdata.public_rest import (
    Json,
    PublicRest,
    RateLimiter,
    RestSettings,
    dec,
    from_ms,
    retryable,
    split_symbol,
    to_ms,
    utcnow,
)
from taos.marketdata.source import MarketDataError, timeframe_delta

DEFAULT_BASE_URL = "https://www.okx.com"
VENUE = "okx"
MIN_INTERVAL_S = 0.2
RECENT_LIMIT = 300
HISTORY_LIMIT = 100
MAX_DEPTH = 400
# Jendela kosong (mis. sebelum pasangan listing) dilompati sampai batas ini per panggilan.
MAX_EMPTY_PAGES = 20
_RATE_LIMITED = frozenset({"50011", "50061", "50001", "50013"})
_BARS = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1H", "4h": "4H", "1d": "1Dutc"}
_CANDLES = "/api/v5/market/candles"
_HISTORY = "/api/v5/market/history-candles"

Row = list[object]


def to_venue_symbol(symbol: str) -> str:
    base, quote = split_symbol(symbol)
    return f"{base}-{quote}"


def unwrap(body: object) -> object:
    data = cast("Json", body)
    code = str(data["code"])
    if code == "0":
        return data["data"]
    message = f"OKX error {code}: {str(data.get('msg', ''))[:200]}"
    if code in _RATE_LIMITED:
        raise retryable(message)
    raise MarketDataError(message, transient=False)


class OkxPublicSource:
    venue = VENUE

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        settings = RestSettings("OKX", base_url, MIN_INTERVAL_S, unwrap)
        self._rest = PublicRest(settings, client=client, clock=clock, sleep=sleep,
                                retry=retry, limiter=limiter)  # fmt: skip

    def quote(self, symbol: str) -> PriceQuote:
        data, received = self._get("/api/v5/market/ticker", symbol, {})
        return self._rest.parse(lambda: _quote(symbol, _only(symbol, data), received))

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        size = str(max(1, min(depth, MAX_DEPTH)))
        data, received = self._get("/api/v5/market/books", symbol, {"sz": size})
        return self._rest.parse(lambda: _book(symbol, _only(symbol, data), depth, received))

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        step = timeframe_delta(timeframe)
        if timeframe not in _BARS:
            raise ValueError(f"OKX has no {timeframe} candles")
        limit = max(1, limit)
        if since is None:
            rows = self._latest_rows(symbol, timeframe, limit)
        else:
            rows = self._rows_from(symbol, timeframe, since, step, limit)
        candles = self._rest.parse(lambda: _candles(symbol, timeframe, rows))
        if since is not None:
            return [c for c in candles if c.open_time >= since][:limit]
        return candles[-limit:]

    def market_rules(self, symbol: str) -> MarketRules:
        params = {"instType": "SPOT", "instId": to_venue_symbol(symbol)}
        data, _received = self._rest.get("/api/v5/public/instruments", params)
        return self._rest.parse(lambda: _rules(symbol, _only(symbol, data)))

    # --- paginasi candle -------------------------------------------------------------------

    def _latest_rows(self, symbol: str, timeframe: str, limit: int) -> list[Row]:
        """Halaman terbaru, lalu mundur lewat history-candles sampai `limit` terpenuhi."""
        page = self._page(_CANDLES, symbol, timeframe, {"limit": str(min(limit, RECENT_LIMIT))})
        rows = list(page)
        while page and len(rows) < limit:
            oldest = min(int(str(row[0])) for row in rows)
            wanted = str(min(limit - len(rows), HISTORY_LIMIT))
            page = self._page(_HISTORY, symbol, timeframe, {"after": str(oldest),
                                                            "limit": wanted})  # fmt: skip
            rows.extend(page)
        return rows

    def _rows_from(
        self, symbol: str, timeframe: str, since: datetime, step: timedelta, limit: int
    ) -> list[Row]:
        """Maju per jendela 100 candle dari `since` sampai `limit` terpenuhi atau melewati kini."""
        rows: list[Row] = []
        cursor, now = since, self._rest.now()
        for _ in range(limit // HISTORY_LIMIT + MAX_EMPTY_PAGES):
            if len(rows) >= limit or cursor > now:
                break
            window_end = cursor + step * HISTORY_LIMIT
            params = {"before": str(to_ms(cursor) - 1), "after": str(to_ms(window_end)),
                      "limit": str(HISTORY_LIMIT)}  # fmt: skip
            rows.extend(self._page(_HISTORY, symbol, timeframe, params))
            cursor = window_end
        return rows

    def _page(self, path: str, symbol: str, timeframe: str, extra: dict[str, str]) -> list[Row]:
        data, _received = self._get(path, symbol, {"bar": _BARS[timeframe], **extra})
        return self._rest.parse(lambda: list(cast("list[Row]", data)))

    def _get(self, path: str, symbol: str, extra: dict[str, str]) -> tuple[object, datetime]:
        return self._rest.get(path, {"instId": to_venue_symbol(symbol), **extra})


def _only(symbol: str, data: object) -> Json:
    items = cast("list[Json]", data)
    if not items:
        raise MarketDataError(f"unknown OKX spot symbol {symbol}", transient=False)
    return items[0]


def _quote(symbol: str, item: Json, received: datetime) -> PriceQuote:
    bid, ask = dec(item["bidPx"], "bidPx"), dec(item["askPx"], "askPx")
    return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, from_ms(item["ts"]), received)


def _book(symbol: str, item: Json, depth: int, received: datetime) -> OrderBook:
    def side(key: str) -> tuple[tuple[Decimal, Decimal], ...]:
        levels = cast("list[list[object]]", item[key])[:depth]
        return tuple((dec(p, "price"), dec(q, "size")) for p, q, *_ in levels)

    return OrderBook(VENUE, symbol, side("bids"), side("asks"), from_ms(item["ts"]), received)


def _candles(symbol: str, timeframe: str, rows: list[Row]) -> list[Candle]:
    unique = {int(str(row[0])): row for row in rows}
    return [_candle(symbol, timeframe, unique[ts]) for ts in sorted(unique)]


def _candle(symbol: str, timeframe: str, row: Row) -> Candle:
    o, h, low, c, v = (dec(value, "candle") for value in row[1:6])
    # `confirm` dari bursa, bukan tebakan jam lokal: "0" = candle masih berjalan.
    closed = str(row[8]) == "1"
    return Candle(VENUE, symbol, timeframe, from_ms(row[0]), o, h, low, c, v, closed=closed)


def _rules(symbol: str, item: Json) -> MarketRules:
    return MarketRules(
        symbol=symbol,
        base=str(item["baseCcy"]),
        quote=str(item["quoteCcy"]),
        tick_size=dec(item["tickSz"], "tickSz").normalize(),
        lot_size=dec(item["lotSz"], "lotSz").normalize(),
        min_qty=dec(item["minSz"], "minSz").normalize(),
        min_notional=Decimal(0),
    )
