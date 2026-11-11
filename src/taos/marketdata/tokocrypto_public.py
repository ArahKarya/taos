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
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

import httpx

from taos.domain.types import Candle, MarketRules, OrderBook, PriceQuote
from taos.llm.retry import RetryPolicy
from taos.marketdata.rest_json import JsonGetter, JsonResponse, dec, plain, utcnow
from taos.marketdata.source import MarketDataError, timeframe_delta

DEFAULT_BASE_URL = "https://www.tokocrypto.site"  # data pasar simbol type 1
RULES_BASE_URL = "https://www.tokocrypto.com"
VENUE = "tokocrypto"
MAIN_SYMBOL_TYPE = 1
KLINES_MAX = 1000
_DEPTH_LIMITS = (5, 10, 20, 50, 100, 500)
_INTERVALS = frozenset({"1m", "5m", "15m", "1h", "4h", "1d"})

Json = dict[str, object]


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
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._rules_url = rules_url.rstrip("/")
        self._http = JsonGetter("Tokocrypto", client=client, clock=clock, sleep=sleep, retry=retry)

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
        response = self._http.get(f"{self._base_url}/api/v3/depth", params)
        return self._http.parse(lambda: _book(symbol, response, depth))

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        if timeframe not in _INTERVALS:
            raise MarketDataError(f"Tokocrypto has no {timeframe} candles", transient=False)
        step = timeframe_delta(timeframe)
        params = {"symbol": market_symbol(symbol), "interval": timeframe,
                  "limit": str(min(limit, KLINES_MAX))}  # fmt: skip
        if since is not None:
            params["startTime"] = str(int(since.timestamp() * 1000))
        response = self._http.get(f"{self._base_url}/api/v3/klines", params)
        now = response.received_ts
        rows = cast("list[list[object]]", response.body)
        return self._http.parse(lambda: [_candle(symbol, timeframe, step, r, now) for r in rows])

    def market_rules(self, symbol: str) -> MarketRules:
        wanted = rules_symbol(symbol)
        response = self._http.get(f"{self._rules_url}/open/v1/common/symbols", {"symbol": wanted})
        entry = self._http.parse(lambda: _entry(response.body, wanted))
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
        return self._http.parse(lambda: _rules(symbol, entry))


def _entry(body: object, wanted: str) -> Json | None:
    envelope = cast("Json", body)
    if envelope.get("code") != 0:
        raise ValueError(f"code {envelope.get('code')}: {envelope.get('msg')}")
    listing = cast("list[Json]", cast("Json", envelope["data"])["list"])
    return next((item for item in listing if item.get("symbol") == wanted), None)


def _book(symbol: str, response: JsonResponse, depth: int) -> OrderBook:
    data = cast("dict[str, list[list[object]]]", response.body)

    def side(key: str) -> tuple[tuple[Decimal, Decimal], ...]:
        return tuple((dec(p, "price"), dec(q, "qty")) for p, q, *_ in data[key][:depth])

    return OrderBook(VENUE, symbol, side("bids"), side("asks"), response.source_ts,
                     response.received_ts)  # fmt: skip


def _candle(
    symbol: str, timeframe: str, step: timedelta, row: list[object], now: datetime
) -> Candle:
    opened = datetime.fromtimestamp(int(str(row[0])) / 1000, tz=UTC)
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
