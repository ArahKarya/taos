"""Data pasar publik Tokocrypto spot (B50), tanpa kunci. Pasangan IDR, simbol TAOS `BTC/IDR`.

Diverifikasi read-only 2026-11-11 terhadap dokumen resmi (tokocrypto.com/apidocs) dan API langsung:
- Pasangan rupiah sekarang ber-quote **IDR** (`BTC_IDR`, 40 pasangan); tidak ada lagi pasangan IDRT.
- Aturan pasar: `GET https://www.tokocrypto.com/open/v1/common/symbols` (dibungkus
  `{code, msg, data: {list}}`, simbol `BTC_IDR`), filter gaya Binance (PRICE_FILTER, LOT_SIZE,
  NOTIONAL/MIN_NOTIONAL dalam IDR).
- Data pasar untuk simbol `type: 1` (MAIN, mesin Binance cloud): `https://www.tokocrypto.site/api/v3/
  {depth,klines}` dengan simbol tanpa garis bawah (`BTCIDR`) dan respons gaya Binance (tanpa
  pembungkus). Limit depth yang sah: 5/10/20/50/100/500; klines maks 1000 per permintaan.
- Simbol `type: 3` (NEXT, mis. `GOAT_IDR`) memakai host lain (`cloudme-toko.2meta.app`) dan belum
  didukung: ditolak dengan pesan jelas.
- `orderTypes` pasangan IDR memuat `STOP_LOSS_LIMIT`: Tokocrypto punya stop native.
Riwayat klines `BTCIDR` dimulai 2025-11-29 (peluncuran pasangan IDR); candle pertama berisi lonjakan
harga peluncuran yang ekstrem.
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
    plain,
    retryable,
    to_ms,
    utcnow,
)
from taos.marketdata.source import MarketDataError, timeframe_delta

DEFAULT_BASE_URL = "https://www.tokocrypto.site"  # data pasar simbol type 1
RULES_BASE_URL = "https://www.tokocrypto.com"
VENUE = "tokocrypto"
MAIN_SYMBOL_TYPE = 1
KLINES_MAX = 1000
_DEPTH_LIMITS = (5, 10, 20, 50, 100, 500)
_INTERVALS = frozenset({"1m", "5m", "15m", "1h", "4h", "1d"})
# Batas laju berbasis bobot gaya Binance (header X-MBX-USED-WEIGHT); jeda klien konservatif.
MIN_INTERVAL_S = 0.1
_RATE_LIMITED_CODES = frozenset({429})


def _data_unwrap(body: object) -> object:
    """Host data type 1 menjawab gaya Binance tanpa envelope."""
    return body


def _rules_unwrap(body: object) -> object:
    """Host /open/v1 membungkus jawaban dalam `{code, msg, data}`; galat datang dengan HTTP 200."""
    envelope = cast("Json", body)
    code = envelope.get("code")
    if code == 0:
        return envelope["data"]
    message = f"Tokocrypto error {code}: {str(envelope.get('msg', ''))[:200]}"
    if code in _RATE_LIMITED_CODES:
        raise retryable(message)
    raise MarketDataError(message, transient=False)


def _parts(symbol: str) -> tuple[str, str]:
    base, sep, quote = symbol.partition("/")
    if not sep or not base.isalnum() or not quote.isalnum():
        raise ValueError(f"symbol must look like BASE/QUOTE, got {symbol!r}")
    return base.upper(), quote.upper()


def market_symbol(symbol: str) -> str:
    """`BTC/IDR` -> `BTCIDR` (endpoint data pasar type 1)."""
    return "".join(_parts(symbol))


def rules_symbol(symbol: str) -> str:
    """`BTC/IDR` -> `BTC_IDR` (endpoint /open/v1)."""
    return "_".join(_parts(symbol))


def depth_limit(depth: int) -> int:
    """Limit sah terkecil yang memuat `depth` level."""
    return next((limit for limit in _DEPTH_LIMITS if limit >= depth), _DEPTH_LIMITS[-1])


class TokocryptoPublicSource:
    venue = VENUE

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        rules_url: str = RULES_BASE_URL,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        # Dua host: data pasar (tokocrypto.site) dan aturan pasar (tokocrypto.com).
        data = RestSettings("Tokocrypto", base_url, MIN_INTERVAL_S, _data_unwrap)
        rules = RestSettings("Tokocrypto", rules_url, MIN_INTERVAL_S, _rules_unwrap)
        self._rest = PublicRest(data, client=client, clock=clock, sleep=sleep, retry=retry,
                                limiter=limiter)  # fmt: skip
        self._rules = PublicRest(rules, client=client, clock=clock, sleep=sleep, retry=retry)

    # --- MarketDataSource ------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        # Ticker buku tidak terdokumentasi untuk type 1; level teratas depth adalah sumber resmi.
        book = self.order_book(symbol, depth=_DEPTH_LIMITS[0])
        bid, ask = book.best_bid, book.best_ask
        if bid is None or ask is None:
            raise MarketDataError(f"empty order book for {symbol}", transient=True)
        return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, book.source_ts,
                          book.received_ts)  # fmt: skip

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        params = {"symbol": market_symbol(symbol), "limit": str(depth_limit(depth))}
        body, source, received = self._rest.get_timed("/api/v3/depth", params)
        return self._rest.parse(lambda: _book(symbol, body, depth, source, received))

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        if timeframe not in _INTERVALS:
            raise MarketDataError(f"Tokocrypto has no {timeframe} candles", transient=False)
        step = timeframe_delta(timeframe)
        params = {"symbol": market_symbol(symbol), "interval": timeframe,
                  "limit": str(min(limit, KLINES_MAX))}  # fmt: skip
        if since is not None:
            params["startTime"] = str(to_ms(since))
        body, now = self._rest.get("/api/v3/klines", params)
        rows = cast("list[list[object]]", body)
        return self._rest.parse(lambda: [_candle(symbol, timeframe, step, r, now) for r in rows])

    def market_rules(self, symbol: str) -> MarketRules:
        wanted = rules_symbol(symbol)
        data, _received = self._rules.get("/open/v1/common/symbols", {"symbol": wanted})
        entry = self._rules.parse(lambda: _entry(data, wanted))
        if entry is None:
            raise MarketDataError(f"unknown Tokocrypto pair {symbol}", transient=False)
        if entry.get("type") != MAIN_SYMBOL_TYPE:
            raise MarketDataError(
                f"{symbol} is a Tokocrypto NEXT (type {entry.get('type')}) pair; only MAIN"
                " (type 1) pairs are supported",
                transient=False,
            )
        if entry.get("spotTradingEnable") != 1:
            raise MarketDataError(f"{symbol} is not tradable on Tokocrypto", transient=True)
        return self._rules.parse(lambda: _rules(symbol, entry))


def _entry(data: object, wanted: str) -> Json | None:
    listing = cast("list[Json]", cast("Json", data)["list"])
    return next((item for item in listing if item.get("symbol") == wanted), None)


def _book(symbol: str, body: object, depth: int, source: datetime, received: datetime) -> OrderBook:
    data = cast("dict[str, list[list[object]]]", body)

    def side(key: str) -> tuple[tuple[Decimal, Decimal], ...]:
        return tuple((dec(p, "price"), dec(q, "qty")) for p, q, *_ in data[key][:depth])

    return OrderBook(VENUE, symbol, side("bids"), side("asks"), source, received)


def _candle(
    symbol: str, timeframe: str, step: timedelta, row: list[object], now: datetime
) -> Candle:
    opened = from_ms(row[0])
    values = [dec(value, "kline") for value in row[1:6]]
    return Candle(VENUE, symbol, timeframe, opened, *values, closed=opened + step <= now)


def _rules(symbol: str, entry: Json) -> MarketRules:
    filters = {str(f["filterType"]): f for f in cast("list[Json]", entry["filters"])}
    notional = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {"minNotional": "0"}
    return MarketRules(
        symbol=symbol,
        base=str(entry["baseAsset"]),
        quote=str(entry["quoteAsset"]),
        tick_size=plain(dec(filters["PRICE_FILTER"]["tickSize"], "tickSize")),
        lot_size=plain(dec(filters["LOT_SIZE"]["stepSize"], "stepSize")),
        min_qty=plain(dec(filters["LOT_SIZE"]["minQty"], "minQty")),
        min_notional=plain(dec(notional["minNotional"], "minNotional")),
    )
