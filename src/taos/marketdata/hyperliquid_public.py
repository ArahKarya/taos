"""Data pasar publik Hyperliquid perps lewat endpoint `info` (F6-3, B34). Tanpa kunci.

Angka Hyperliquid berupa string dan dibaca sebagai `Decimal`; JSON dibaca dengan
`parse_float=Decimal` sehingga tidak ada nilai yang lewat float (aturan #3). Simbol gaya CCXT
`BTC/USDC:USDC` dipetakan ke coin `BTC`.

Aturan pasar diturunkan dari metadata:
- lot = 10^-szDecimals;
- tick = 10^-(6 - szDecimals): batas desimal harga perps, konservatif;
- nilai order minimum 10 USDC;
- maintenance margin = 1 / (2 x maxLeverage), pendekatan dari tabel margin Hyperliquid.
"""

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from typing import cast

import httpx

from taos.domain.types import Candle, MarketRules, OrderBook, PriceQuote
from taos.llm.retry import RetryPolicy
from taos.marketdata.source import MarketDataError, timeframe_delta

DEFAULT_BASE_URL = "https://api.hyperliquid.xyz"
VENUE = "hyperliquid"
QUOTE = "USDC"
MIN_NOTIONAL = Decimal(10)
META_TTL = timedelta(seconds=60)
_PRICE_DECIMALS = 6
_TRANSIENT = frozenset({429})
_INTERVALS = {"1m", "5m", "15m", "1h", "4h", "1d"}

Json = dict[str, object]


def coin_of(symbol: str) -> str:
    base, sep, rest = symbol.partition("/")
    if not sep or not base or not rest.startswith(QUOTE):
        raise ValueError(f"symbol must look like BASE/{QUOTE}:{QUOTE}, got {symbol!r}")
    return base.upper()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _dec(value: object, what: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{what} is not a decimal: {value!r}") from None
    if not parsed.is_finite():
        raise ValueError(f"{what} is not finite")
    return parsed


class HyperliquidPublicSource:
    venue = VENUE

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)
        self._clock = clock
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=5)
        self._meta: tuple[datetime, dict[str, tuple[Json, Json]]] | None = None

    @property
    def base_url(self) -> str:
        """Jaringan sumber ini; stream WebSocket harus memakai jaringan yang sama (B51)."""
        return self._base_url

    # --- MarketDataSource ------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        book = self.order_book(symbol, depth=1)
        bid, ask = book.best_bid, book.best_ask
        if bid is None or ask is None:
            raise MarketDataError(f"empty order book for {symbol}", transient=True)
        return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, book.source_ts,
                          book.received_ts)  # fmt: skip

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        body, received = self._post({"type": "l2Book", "coin": coin_of(symbol)})
        return self._parse(lambda: _book(symbol, cast("Json", body), depth, received))

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        if timeframe not in _INTERVALS:
            raise MarketDataError(f"unsupported timeframe {timeframe}", transient=False)
        step = timeframe_delta(timeframe)
        end = self._clock()
        start = since or end - step * limit
        request = {"coin": coin_of(symbol), "interval": timeframe,
                   "startTime": _ms(start), "endTime": _ms(end)}  # fmt: skip
        body, _received = self._post({"type": "candleSnapshot", "req": request})
        rows = self._parse(lambda: [_candle(symbol, timeframe, step, cast("Json", r), end)
                                    for r in cast("list[object]", body)])  # fmt: skip
        # Dengan `since`, pemanggil membaca per halaman maju (backtest): ambil yang pertama.
        # Tanpa `since`: candle terbaru. Hyperliquid hanya menyimpan ~5000 candle per interval.
        return rows[:limit] if since is not None else rows[-limit:]

    def market_rules(self, symbol: str) -> MarketRules:
        asset, _ctx = self._asset(symbol)
        return self._parse(lambda: _rules(symbol, asset))

    # --- khusus perps ----------------------------------------------------------------------

    def funding_rate(self, symbol: str) -> Decimal:
        """Rate funding per jam saat ini (positif: long membayar short)."""
        _asset, ctx = self._asset(symbol, fresh=True)
        return self._parse(lambda: _dec(ctx["funding"], "funding"))

    def mark_price(self, symbol: str) -> Decimal:
        _asset, ctx = self._asset(symbol, fresh=True)
        return self._parse(lambda: _dec(ctx["markPx"], "markPx"))

    # --- metadata --------------------------------------------------------------------------

    def _asset(self, symbol: str, *, fresh: bool = False) -> tuple[Json, Json]:
        coin = coin_of(symbol)
        now = self._clock()
        if fresh or self._meta is None or now - self._meta[0] > META_TTL:
            body, _received = self._post({"type": "metaAndAssetCtxs"})
            self._meta = (now, self._parse(lambda: _index(body)))
        try:
            return self._meta[1][coin]
        except KeyError:
            raise MarketDataError(f"unknown Hyperliquid asset {coin}", transient=False) from None

    # --- HTTP ------------------------------------------------------------------------------

    def _parse[T](self, build: Callable[[], T]) -> T:
        try:
            return build()
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise MarketDataError(
                f"malformed response from Hyperliquid: {exc}", transient=False
            ) from None

    def _post(self, payload: Json) -> tuple[object, datetime]:
        last: MarketDataError | None = None
        for attempt in range(1, self._retry.max_attempts + 1):
            try:
                return self._post_once(payload)
            except MarketDataError as error:
                if not error.transient or attempt == self._retry.max_attempts:
                    raise
                last = error
                self._sleep(min(self._retry.max_delay, self._retry.base_delay * 2 ** (attempt - 1)))
        raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover

    def _post_once(self, payload: Json) -> tuple[object, datetime]:
        try:
            response = self._client.post(f"{self._base_url}/info", json=payload)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status != HTTPStatus.OK:
            transient = status in _TRANSIENT or status >= HTTPStatus.INTERNAL_SERVER_ERROR
            raise MarketDataError(f"Hyperliquid returned {status}"[:300], transient=transient)
        try:
            return json.loads(response.content, parse_float=Decimal), received
        except ValueError:
            raise MarketDataError("malformed response from Hyperliquid: not JSON",
                                  transient=False) from None  # fmt: skip


def _index(body: object) -> dict[str, tuple[Json, Json]]:
    meta, ctxs = cast("list[object]", body)
    universe = cast("list[Json]", cast("Json", meta)["universe"])
    contexts = cast("list[Json]", ctxs)
    return {str(asset["name"]).upper(): (asset, ctx) for asset, ctx in zip(universe, contexts,
                                                                          strict=True)}  # fmt: skip


def _rules(symbol: str, asset: Json) -> MarketRules:
    decimals = int(str(asset["szDecimals"]))
    max_leverage = _dec(asset["maxLeverage"], "maxLeverage")
    lot = Decimal(1).scaleb(-decimals)
    tick = Decimal(1).scaleb(-max(_PRICE_DECIMALS - decimals, 0))
    return MarketRules(
        symbol=symbol, base=coin_of(symbol), quote=QUOTE, tick_size=tick, lot_size=lot,
        min_qty=lot, min_notional=MIN_NOTIONAL,
        maintenance_margin=Decimal(1) / (2 * max_leverage), max_leverage=max_leverage,
    )  # fmt: skip


def _book(symbol: str, body: Json, depth: int, received: datetime) -> OrderBook:
    bids, asks = cast("list[list[Json]]", body["levels"])
    source = datetime.fromtimestamp(int(str(body["time"])) / 1000, tz=UTC)

    def side(levels: list[Json]) -> tuple[tuple[Decimal, Decimal], ...]:
        return tuple((_dec(lv["px"], "px"), _dec(lv["sz"], "sz")) for lv in levels[:depth])

    return OrderBook(VENUE, symbol, side(bids), side(asks), source, received)


def _candle(symbol: str, timeframe: str, step: timedelta, row: Json, now: datetime) -> Candle:
    opened = datetime.fromtimestamp(int(str(row["t"])) / 1000, tz=UTC)
    return Candle(VENUE, symbol, timeframe, opened, _dec(row["o"], "o"), _dec(row["h"], "h"),
                  _dec(row["l"], "l"), _dec(row["c"], "c"), _dec(row["v"], "v"),
                  closed=opened + step <= now)  # fmt: skip


def _ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)
