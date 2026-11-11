"""Data pasar publik Indodax spot (B50), tanpa kunci. Pasangan IDR, simbol TAOS `BTC/IDR`.

Endpoint (diverifikasi read-only 2026-11-11, dokumen resmi `Public-RestAPI.md` Indodax):
- `/api/ticker/{btcidr}`: bid (`buy`), ask (`sell`), `server_time` dalam detik;
- `/api/depth/{btcidr}`: `buy`/`sell` berupa [harga, qty] string (150 level, tanpa parameter limit);
- `/api/pairs` dan `/api/price_increments`: aturan pasar (min order dalam IDR, qty min, langkah qty,
  tick harga);
- `/tradingview/history_v2`: OHLC dengan `from`/`to` (detik) dan `tf` 1/5/15/60/240/1D. Harga OHLC
  berupa angka JSON (dibaca sebagai `Decimal`), volume berupa string. Riwayat 1 menit hanya ~9 hari.

Batas laju publik 180 permintaan/menit per IP. Ticker/depth disajikan lewat cache CDN (max-age 30
detik), jadi waktu sumber diambil dari `server_time` / `Last-Modified`, bukan waktu respons.
Galat Indodax (mis. pasangan tidak dikenal) datang sebagai HTTP 200 dengan kunci `error`.
Trade API Indodax hanya menerima order `limit`/`market` (v2 menolak `STOP_LIMIT`): tidak ada stop
native lewat API, sehingga paper memakai stop guardian.
"""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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
    plain,
    utcnow,
)
from taos.marketdata.source import MarketDataError, timeframe_delta

DEFAULT_BASE_URL = "https://indodax.com"
VENUE = "indodax"
META_TTL = timedelta(minutes=10)
RATE_LIMIT_PER_MIN = 180  # dokumen resmi Public-RestAPI.md, per IP
MIN_INTERVAL_S = 60 / RATE_LIMIT_PER_MIN
_TIMEFRAMES = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "4h": "240", "1d": "1D"}


def _parts(symbol: str) -> tuple[str, str]:
    base, sep, quote = symbol.partition("/")
    if not sep or not base.isalnum() or not quote.isalnum():
        raise ValueError(f"symbol must look like BASE/QUOTE, got {symbol!r}")
    return base.lower(), quote.lower()


def unwrap(body: object) -> object:
    """Galat Indodax datang sebagai HTTP 200 berisi `error`/`error_description`."""
    data = cast("Json", body) if isinstance(body, dict) else None
    if data is not None and "error" in data:
        detail = data.get("error_description") or data.get("error")
        raise MarketDataError(f"Indodax error: {detail}"[:300], transient=False)
    return cast("object", body)


def pair_id(symbol: str) -> str:
    """`BTC/IDR` -> `btcidr` (ticker, depth)."""
    return "".join(_parts(symbol))


def ticker_id(symbol: str) -> str:
    """`BTC/IDR` -> `btc_idr` (pairs, price_increments)."""
    return "_".join(_parts(symbol))


class IndodaxPublicSource:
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
        settings = RestSettings("Indodax", base_url, MIN_INTERVAL_S, unwrap)
        self._rest = PublicRest(settings, client=client, clock=clock, sleep=sleep,
                                retry=retry, limiter=limiter)  # fmt: skip
        self._meta: tuple[datetime, dict[str, Json], dict[str, object]] | None = None

    # --- MarketDataSource ------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        body, _source, received = self._rest.get_timed(f"/api/ticker/{pair_id(symbol)}")
        return self._rest.parse(lambda: _quote(symbol, body, received))

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        body, source, received = self._rest.get_timed(f"/api/depth/{pair_id(symbol)}")
        return self._rest.parse(lambda: _book(symbol, body, depth, source, received))

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        code = _TIMEFRAMES.get(timeframe)
        if code is None:
            raise MarketDataError(f"Indodax has no {timeframe} candles", transient=False)
        step = timeframe_delta(timeframe)
        now = self._rest.now()
        start = since if since is not None else now - step * limit
        end = min(start + step * limit, now)
        if start >= end:
            return []
        params = {"symbol": pair_id(symbol).upper(), "tf": code,
                  "from": str(int(start.timestamp())), "to": str(int(end.timestamp()))}  # fmt: skip
        body, _received = self._rest.get("/tradingview/history_v2", params)
        rows = self._rest.parse(lambda: [_candle(symbol, timeframe, step, cast("Json", r), now)
                                         for r in cast("list[object]", body)])  # fmt: skip
        # Dengan `since` pemanggil membaca maju per halaman (backtest); tanpa itu: yang terbaru.
        return rows[:limit] if since is not None else rows[-limit:]

    def market_rules(self, symbol: str) -> MarketRules:
        key = ticker_id(symbol)
        pairs, increments = self._metadata()
        entry = pairs.get(key)
        if entry is None or key not in increments:
            raise MarketDataError(f"unknown Indodax pair {symbol}", transient=False)
        if entry.get("is_maintenance") or entry.get("is_market_suspended"):
            raise MarketDataError(f"{symbol} is suspended on Indodax", transient=True)
        return self._rest.parse(lambda: _rules(symbol, entry, increments[key]))

    # --- metadata dan HTTP -----------------------------------------------------------------

    def _metadata(self) -> tuple[dict[str, Json], dict[str, object]]:
        now = self._rest.now()
        if self._meta is None or now - self._meta[0] > META_TTL:
            pairs, _received = self._rest.get("/api/pairs", {})
            increments, _received = self._rest.get("/api/price_increments", {})
            index = self._rest.parse(lambda: _index(pairs))
            steps = self._rest.parse(
                lambda: cast("dict[str, object]", cast("Json", increments)["increments"])
            )
            self._meta = (now, index, steps)
        return self._meta[1], self._meta[2]


def _index(body: object) -> dict[str, Json]:
    return {str(entry["ticker_id"]): entry for entry in cast("list[Json]", body)}


def _quote(symbol: str, body: object, received: datetime) -> PriceQuote:
    ticker = cast("Json", cast("Json", body)["ticker"])
    bid, ask = dec(ticker["buy"], "buy"), dec(ticker["sell"], "sell")
    source = datetime.fromtimestamp(int(str(ticker["server_time"])), tz=UTC)
    return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, source, received)


def _book(symbol: str, body: object, depth: int, source: datetime, received: datetime) -> OrderBook:
    data = cast("dict[str, list[list[object]]]", body)

    def side(key: str) -> tuple[tuple[Decimal, Decimal], ...]:
        return tuple((dec(p, "price"), dec(q, "qty")) for p, q, *_ in data[key][:depth])

    return OrderBook(VENUE, symbol, side("buy"), side("sell"), source, received)


def _candle(symbol: str, timeframe: str, step: timedelta, row: Json, now: datetime) -> Candle:
    opened = datetime.fromtimestamp(int(str(row["Time"])), tz=UTC)
    return Candle(VENUE, symbol, timeframe, opened, dec(row["Open"], "Open"),
                  dec(row["High"], "High"), dec(row["Low"], "Low"), dec(row["Close"], "Close"),
                  dec(row["Volume"], "Volume"), closed=opened + step <= now)  # fmt: skip


def _rules(symbol: str, entry: Json, increment: object) -> MarketRules:
    # Istilah Indodax terbalik: `base_currency` = mata uang harga (IDR), `traded_currency` = aset.
    return MarketRules(
        symbol=symbol,
        base=str(entry["traded_currency"]).upper(),
        quote=str(entry["base_currency"]).upper(),
        tick_size=plain(dec(increment, "increment")),
        lot_size=plain(dec(entry["quantity_increment"], "quantity_increment")),
        min_qty=plain(dec(entry["trade_min_traded_currency"], "trade_min_traded_currency")),
        min_notional=plain(dec(entry["trade_min_base_currency"], "trade_min_base_currency")),
    )
