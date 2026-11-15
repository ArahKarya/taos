"""Data pasar dari REST publik Binance spot (tanpa kunci).

Angka dari Binance berupa string dan dibaca langsung sebagai `Decimal`; JSON dibaca dengan
`parse_float=Decimal` agar angka non-string pun tidak pernah lewat float. Endpoint ticker dan depth
tidak membawa timestamp, jadi timestamp sumber diambil dari header `Date` server (resolusi detik).
"""

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import cast

import httpx

from taos.domain.types import Candle, MarketRules, OrderBook, PriceQuote
from taos.llm.retry import RetryPolicy
from taos.marketdata.source import MarketDataError, RateLimitedError, timeframe_delta

# Endpoint resmi Binance khusus data pasar publik. api.binance.com sering diblokir DNS di
# beberapa jaringan (mis. ISP Indonesia), sedangkan endpoint ini tetap bisa dijangkau.
DEFAULT_BASE_URL = "https://data-api.binance.vision"
VENUE = "binance"
_TRANSIENT = frozenset({418, 429})


def to_venue_symbol(symbol: str) -> str:
    base, sep, quote = symbol.partition("/")
    if not sep or not base or not quote:
        raise ValueError(f"symbol must look like BASE/QUOTE, got {symbol!r}")
    return f"{base}{quote}".upper()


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


class BinancePublicSource:
    venue = VENUE

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy | None = None,
        retry_rate_limited: bool = True,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)
        self._clock = clock
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=5)
        # Data Hub: 418/429 menghentikan seluruh run (tanpa percobaan ulang tak bertempo di sini).
        self._retry_rate_limited = retry_rate_limited

    @property
    def base_url(self) -> str:
        """Jaringan sumber ini; stream WebSocket harus memakai jaringan yang sama (B51)."""
        return self._base_url

    # --- API -------------------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        body, source_ts, received = self._get(
            "/api/v3/ticker/bookTicker", {"symbol": to_venue_symbol(symbol)}
        )
        return self._parse(lambda: self._quote(symbol, body, source_ts, received))

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        body, source_ts, received = self._get(
            "/api/v3/depth", {"symbol": to_venue_symbol(symbol), "limit": str(depth)}
        )
        return self._parse(lambda: self._book(symbol, body, source_ts, received))

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        timeframe_delta(timeframe)
        params = {"symbol": to_venue_symbol(symbol), "interval": timeframe, "limit": str(limit)}
        if since is not None:
            params["startTime"] = str(int(since.timestamp() * 1000))
        body, _source_ts, received = self._get("/api/v3/klines", params)
        rows = cast("list[list[object]]", body)
        return self._parse(lambda: [self._candle(symbol, timeframe, r, received) for r in rows])

    def server_time(self) -> datetime:
        """Jam server Binance (`/api/v3/time`), untuk keputusan "candle sudah tertutup" yang tidak
        bergantung pada jam lokal (Pi tanpa RTC)."""
        body, _ts, _received = self._get("/api/v3/time", {})
        try:
            ms = int(cast("dict[str, object]", body)["serverTime"])  # type: ignore[call-overload]
        except (KeyError, TypeError, ValueError):
            raise MarketDataError("malformed server time", transient=False) from None
        return datetime.fromtimestamp(ms // 1000, tz=UTC)

    def market_rules(self, symbol: str) -> MarketRules:
        body, _ts, _received = self._get(
            "/api/v3/exchangeInfo", {"symbol": to_venue_symbol(symbol)}
        )
        return self._parse(lambda: self._rules(symbol, body))

    # --- parsing ---------------------------------------------------------------------------

    def _quote(
        self, symbol: str, body: object, source_ts: datetime, received: datetime
    ) -> PriceQuote:
        data = cast("dict[str, object]", body)
        bid, ask = _dec(data["bidPrice"], "bidPrice"), _dec(data["askPrice"], "askPrice")
        return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, source_ts, received)

    def _book(
        self, symbol: str, body: object, source_ts: datetime, received: datetime
    ) -> OrderBook:
        data = cast("dict[str, list[list[object]]]", body)

        def levels(key: str) -> tuple[tuple[Decimal, Decimal], ...]:
            return tuple((_dec(p, "price"), _dec(q, "qty")) for p, q, *_ in data[key])

        return OrderBook(VENUE, symbol, levels("bids"), levels("asks"), source_ts, received)

    def _candle(self, symbol: str, timeframe: str, row: list[object], now: datetime) -> Candle:
        open_ms, close_ms = int(cast("int", row[0])), int(cast("int", row[6]))
        values = [_dec(v, "kline") for v in row[1:6]]
        close_time = datetime.fromtimestamp((close_ms + 1) / 1000, tz=UTC)
        return Candle(
            VENUE,
            symbol,
            timeframe,
            datetime.fromtimestamp(open_ms / 1000, tz=UTC),
            *values,
            closed=close_time <= now,
        )

    def _rules(self, symbol: str, body: object) -> MarketRules:
        info = cast("dict[str, list[dict[str, object]]]", body)["symbols"][0]
        filters = {
            str(f["filterType"]): f for f in cast("list[dict[str, object]]", info["filters"])
        }
        notional = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {"minNotional": "0"}
        return MarketRules(
            symbol=symbol,
            base=str(info["baseAsset"]),
            quote=str(info["quoteAsset"]),
            tick_size=_dec(filters["PRICE_FILTER"]["tickSize"], "tickSize").normalize(),
            lot_size=_dec(filters["LOT_SIZE"]["stepSize"], "stepSize").normalize(),
            min_qty=_dec(filters["LOT_SIZE"]["minQty"], "minQty").normalize(),
            min_notional=_dec(notional["minNotional"], "minNotional").normalize(),
        )

    def _parse[T](self, build: Callable[[], T]) -> T:
        try:
            return build()
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise MarketDataError(
                f"malformed response from Binance: {exc}", transient=False
            ) from None

    # --- HTTP ------------------------------------------------------------------------------

    def _get(self, path: str, params: dict[str, str]) -> tuple[object, datetime, datetime]:
        last: MarketDataError | None = None
        for attempt in range(1, self._retry.max_attempts + 1):
            try:
                return self._get_once(path, params)
            except MarketDataError as error:
                halted = isinstance(error, RateLimitedError) and not self._retry_rate_limited
                if not error.transient or halted or attempt == self._retry.max_attempts:
                    raise
                last = error
                self._sleep(min(self._retry.max_delay, self._retry.base_delay * 2 ** (attempt - 1)))
        raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover

    def _get_once(self, path: str, params: dict[str, str]) -> tuple[object, datetime, datetime]:
        try:
            response = self._client.get(f"{self._base_url}{path}", params=params)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        if response.status_code != HTTPStatus.OK:
            raise self._status_error(response)
        try:
            body: object = json.loads(response.content, parse_float=Decimal)
        except ValueError:
            raise MarketDataError(
                "malformed response from Binance: not JSON", transient=False
            ) from None
        return body, _server_time(response) or received, received

    def _status_error(self, response: httpx.Response) -> MarketDataError:
        status = response.status_code
        try:
            detail = str(cast("dict[str, object]", response.json()).get("msg", ""))
        except ValueError:
            detail = response.text[:200]
        transient = status in _TRANSIENT or status >= HTTPStatus.INTERNAL_SERVER_ERROR
        if status in _TRANSIENT:
            return RateLimitedError(
                f"Binance returned {status}: {detail}"[:300],
                status=status,
                retry_after_s=_retry_after(response),
            )
        return MarketDataError(f"Binance returned {status}: {detail}"[:300], transient=transient)


_MAX_RETRY_AFTER_S = 3 * 24 * 3600


def _retry_after(response: httpx.Response) -> int | None:
    raw = response.headers.get("retry-after", "")
    return min(int(raw), _MAX_RETRY_AFTER_S) if raw.isascii() and raw.isdigit() else None


def _server_time(response: httpx.Response) -> datetime | None:
    header = response.headers.get("date")
    if not header:
        return None
    try:
        return parsedate_to_datetime(header).astimezone(UTC)
    except (TypeError, ValueError):
        return None
