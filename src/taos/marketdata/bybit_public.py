"""Data pasar spot Bybit dari REST publik v5 (B50, paper/shadow). Tanpa kunci.

Envelope `{retCode, retMsg, result, time}`; `retCode` 0 berarti sukses, 10006 berarti terlalu
sering (diulang). Angka berupa string dan dibaca sebagai `Decimal`.

- Kline Bybit urut terbaru dulu dan tidak membawa tanda tutup: candle dianggap tutup bila
  `open + timeframe <= sekarang`. Satu permintaan maksimal 1000 baris; backtest membaca per
  halaman lewat `since` (jendela `start..end` selebar `limit` candle).
- Aturan pasar: tick = `priceFilter.tickSize`, lot = `lotSizeFilter.basePrecision`, qty minimum
  = `minOrderQty` (bila masih ada) atau lot, notional minimum = `minOrderAmt` (dalam quote).
- Batas resmi: 600 permintaan / 5 detik per IP; lewat batas itu Bybit membalas 403 dan mem-ban IP
  >= 10 menit. Pembatas klien memakai jeda 0,1 detik (<= 10/detik), jauh di bawah batas.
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

DEFAULT_BASE_URL = "https://api.bybit.com"
VENUE = "bybit"
MIN_INTERVAL_S = 0.1
MAX_KLINES = 1000
MAX_DEPTH = 200
_RATE_LIMITED = frozenset({10006, 10018})
_INTERVALS = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "4h": "240", "1d": "D"}


def to_venue_symbol(symbol: str) -> str:
    base, quote = split_symbol(symbol)
    return f"{base}{quote}"


def unwrap(body: object) -> object:
    data = cast("Json", body)
    code = int(str(data["retCode"]))
    if code == 0:
        return data
    message = f"Bybit error {code}: {str(data.get('retMsg', ''))[:200]}"
    if code in _RATE_LIMITED:
        raise retryable(message)
    raise MarketDataError(message, transient=False)


class BybitPublicSource:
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
        settings = RestSettings("Bybit", base_url, MIN_INTERVAL_S, unwrap)
        self._rest = PublicRest(settings, client=client, clock=clock, sleep=sleep,
                                retry=retry, limiter=limiter)  # fmt: skip

    def quote(self, symbol: str) -> PriceQuote:
        body, received = self._get("/v5/market/tickers", symbol, {})
        return self._rest.parse(lambda: _quote(symbol, body, received))

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        limit = str(max(1, min(depth, MAX_DEPTH)))
        body, received = self._get("/v5/market/orderbook", symbol, {"limit": limit})
        return self._rest.parse(lambda: _book(symbol, body, depth, received))

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        step = timeframe_delta(timeframe)
        if timeframe not in _INTERVALS:
            raise ValueError(f"Bybit has no {timeframe} candles")
        size = max(1, min(limit, MAX_KLINES))
        params = {"interval": _INTERVALS[timeframe], "limit": str(size)}
        if since is not None:
            params["start"] = str(to_ms(since))
            params["end"] = str(to_ms(since + step * size) - 1)
        body, received = self._get("/v5/market/kline", symbol, params)
        rows = self._rest.parse(lambda: _rows(body))
        candles = self._rest.parse(
            lambda: [_candle(symbol, timeframe, step, row, received) for row in rows]
        )
        return sorted(candles, key=lambda c: c.open_time)  # Bybit: terbaru dulu

    def market_rules(self, symbol: str) -> MarketRules:
        body, _received = self._get("/v5/market/instruments-info", symbol, {})
        return self._rest.parse(lambda: _rules(symbol, _only(symbol, body)))

    def _get(self, path: str, symbol: str, extra: dict[str, str]) -> tuple[object, datetime]:
        params = {"category": "spot", "symbol": to_venue_symbol(symbol), **extra}
        return self._rest.get(path, params)


def _result(body: object) -> Json:
    return cast("Json", cast("Json", body)["result"])


def _rows(body: object) -> list[list[object]]:
    return cast("list[list[object]]", _result(body)["list"])


def _only(symbol: str, body: object) -> Json:
    items = cast("list[Json]", _result(body)["list"])
    if not items:
        raise MarketDataError(f"unknown Bybit spot symbol {symbol}", transient=False)
    return items[0]


def _quote(symbol: str, body: object, received: datetime) -> PriceQuote:
    item = _only(symbol, body)
    bid, ask = dec(item["bid1Price"], "bid1Price"), dec(item["ask1Price"], "ask1Price")
    source_ts = from_ms(cast("Json", body)["time"])
    return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, source_ts, received)


def _book(symbol: str, body: object, depth: int, received: datetime) -> OrderBook:
    result = _result(body)

    def side(key: str) -> tuple[tuple[Decimal, Decimal], ...]:
        levels = cast("list[list[object]]", result[key])[:depth]
        return tuple((dec(p, "price"), dec(q, "size")) for p, q, *_ in levels)

    return OrderBook(VENUE, symbol, side("b"), side("a"), from_ms(result["ts"]), received)


def _candle(
    symbol: str, timeframe: str, step: timedelta, row: list[object], now: datetime
) -> Candle:
    opened = from_ms(row[0])
    o, h, low, c, v = (dec(value, "kline") for value in row[1:6])
    return Candle(VENUE, symbol, timeframe, opened, o, h, low, c, v, closed=opened + step <= now)


def _rules(symbol: str, item: Json) -> MarketRules:
    lot_filter = cast("Json", item["lotSizeFilter"])
    price_filter = cast("Json", item["priceFilter"])
    lot = dec(lot_filter["basePrecision"], "basePrecision").normalize()
    raw_min_qty = lot_filter.get("minOrderQty")
    min_qty = dec(raw_min_qty, "minOrderQty").normalize() if raw_min_qty else lot
    return MarketRules(
        symbol=symbol,
        base=str(item["baseCoin"]),
        quote=str(item["quoteCoin"]),
        tick_size=dec(price_filter["tickSize"], "tickSize").normalize(),
        lot_size=lot,
        min_qty=min_qty,
        min_notional=dec(lot_filter["minOrderAmt"], "minOrderAmt").normalize(),
    )
