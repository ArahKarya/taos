"""Data pasar DEX Solana dari API quote publik Jupiter (F7-1, B42). Tanpa kunci.

Endpoint: `GET https://lite-api.jup.ag/swap/v1/quote` (inputMint, outputMint, amount dalam unit
terkecil, swapMode ExactIn/ExactOut, slippageBps). Jumlah di respons berupa string unit terkecil
dan dikonversi eksak ke `Decimal`; `priceImpactPct` adalah PECAHAN (0.0168 = 1.68%, diverifikasi
dengan quote 200k SOL pada 2026-11-11). JSON dibaca dengan `parse_float=Decimal` (aturan #3).

Harga dan book sintetis, untuk `BASE/QUOTE` dan ukuran acuan N (token quote):
- level k: quote beli ExactIn `N x m_k` QUOTE -> q_k BASE, lalu quote jual ExactIn q_k BASE ->
  p_k QUOTE. Ask = harga marginal biaya beli antar-level, bid = harga marginal hasil jual;
- `quote()` = level pertama (bid p_1/q_1, ask N.m_1/q_1); `order_book()` = semua level, supaya
  R7 (estimasi slippage) dan R13 (likuiditas) punya kedalaman nyata dari router.

Batas laju (budget): lite-api gratis membatasi ~5 permintaan per 10 detik per IP (header
`x-ratelimit-*`, diamati 2026-11-11). Satu level = 2 permintaan. Quote di-cache `quote_ttl`
(default 5 s), jadi feed harga + feed guardian bersama hanya ~2 permintaan / 5 s per simbol;
book (level tambahan) hanya diambil saat Risk Engine butuh, dan fill paper 1 permintaan per
order. Pembatas laju sisi klien (jendela geser) menahan permintaan sebelum kena 429; 429/5xx
tetap dicoba ulang dengan backoff. Satu simbol per profil DEX adalah ukuran yang aman.

Candle tidak ada di Jupiter: diteruskan ke sumber acuan (Binance publik) memakai simbol
`reference` token base (mis. SOL/USDT untuk SOL/USDC) lalu diberi label venue/simbol TAOS.
Selisih USDT/USDC diabaikan (keduanya stablecoin dolar); harga eksekusi selalu dari Jupiter.
"""

import json
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from typing import Protocol, cast

import httpx

from taos.domain.onchain import Token
from taos.domain.types import Candle, Level, MarketRules, OrderBook, PriceQuote
from taos.llm.retry import RetryPolicy
from taos.marketdata.source import MarketDataError

DEFAULT_BASE_URL = "https://lite-api.jup.ag"
QUOTE_PATH = "/swap/v1/quote"
VENUE = "jupiter"
RATE_LIMIT_CALLS = 5
RATE_LIMIT_WINDOW_S = 10.0
_HUNDRED = Decimal(100)

Json = dict[str, object]


class UnknownSymbolError(MarketDataError, KeyError):
    """Simbol/token tidak ada di registry venue: tidak pernah dikirim ke Jupiter."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)

    def __str__(self) -> str:
        return str(self.args[0])


class CandleSource(Protocol):
    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...


@dataclass(frozen=True)
class JupiterSettings:
    quote_notional: Decimal = Decimal(100)
    book_multiples: tuple[int, ...] = (1, 10)
    quote_ttl: timedelta = timedelta(seconds=5)
    slippage_bps: int = 50
    min_notional: Decimal = Decimal(1)


@dataclass(frozen=True)
class SwapQuote:
    """Quote Jupiter untuk satu swap, jumlah dalam token (bukan unit)."""

    input: Token
    output: Token
    in_amount: Decimal
    out_amount: Decimal
    price_impact_pct: Decimal  # persen (Jupiter mengirim pecahan)
    received_ts: datetime


@dataclass(frozen=True)
class _Leg:
    """Satu level ladder: beli `cost` QUOTE -> `qty` BASE, jual `qty` BASE -> `proceeds`."""

    cost: Decimal
    qty: Decimal
    proceeds: Decimal
    fetched: datetime


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class _RateLimiter:
    """Jendela geser: paling banyak `calls` permintaan per `window` detik (monotonic)."""

    calls: int
    window: float
    monotonic: Callable[[], float]
    sleep: Callable[[float], None]
    _sent: deque[float] = field(default_factory=deque[float])

    def acquire(self) -> None:
        now = self.monotonic()
        while self._sent and self._sent[0] <= now - self.window:
            self._sent.popleft()
        if len(self._sent) >= self.calls:
            wait = self._sent[0] + self.window - now
            self.sleep(wait)
            now += wait
            self._sent.popleft()
        self._sent.append(now)


class JupiterQuoteSource:
    venue = VENUE

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        tokens: Mapping[str, Token],
        reference: CandleSource,
        *,
        settings: JupiterSettings | None = None,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.tokens = dict(tokens)
        self.reference = reference
        self.settings = settings or JupiterSettings()
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)
        self._clock = clock
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=1, max_delay=10)
        self._limiter = _RateLimiter(RATE_LIMIT_CALLS, RATE_LIMIT_WINDOW_S, monotonic, sleep)
        self._legs: dict[tuple[str, int], _Leg] = {}
        # Feed harga, feed guardian, dan venue berbagi satu sumber dari thread berbeda.
        self._lock = threading.RLock()

    # --- MarketDataSource ------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        base, quote = self.pair(symbol)
        leg = self._leg(base, quote, self.settings.book_multiples[0])
        bid, ask = leg.proceeds / leg.qty, leg.cost / leg.qty
        if bid > ask:
            raise MarketDataError(f"crossed Jupiter quote for {symbol}", transient=True)
        return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, leg.fetched, leg.fetched)

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        base, quote = self.pair(symbol)
        multiples = self.settings.book_multiples[: max(depth, 1)]
        legs = [self._leg(base, quote, m) for m in multiples]
        oldest = min(leg.fetched for leg in legs)
        asks, bids = _levels(legs)
        return OrderBook(VENUE, symbol, bids, asks, oldest, oldest)

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        base, _quote = self.pair(symbol)
        if base.reference is None:
            raise UnknownSymbolError(f"{base.symbol} has no reference symbol for candles")
        rows = self.reference.candles(base.reference, timeframe, since=since, limit=limit)
        return [replace(c, venue=VENUE, symbol=symbol) for c in rows]

    def market_rules(self, symbol: str) -> MarketRules:
        base, quote = self.pair(symbol)
        return MarketRules(
            symbol=symbol, base=base.symbol, quote=quote.symbol, tick_size=quote.step,
            lot_size=base.step, min_qty=base.step, min_notional=self.settings.min_notional,
        )  # fmt: skip

    # --- khusus DEX ------------------------------------------------------------------------

    def pair(self, symbol: str) -> tuple[Token, Token]:
        base, sep, quote = symbol.partition("/")
        if not sep or base not in self.tokens or quote not in self.tokens:
            raise UnknownSymbolError(f"{symbol} is not in the venue token registry")
        return self.tokens[base], self.tokens[quote]

    def swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, exact_out: bool = False
    ) -> SwapQuote:
        """Quote segar (tanpa cache) untuk satu swap. `amount` = input (ExactIn) atau output."""
        source, target = self.tokens[input_symbol], self.tokens[output_symbol]
        units = (target if exact_out else source).to_units(amount)
        if units <= 0:
            raise MarketDataError("swap amount is below one on-chain unit", transient=False)
        with self._lock:
            body, received = self._get(source, target, units, exact_out=exact_out)
        return self._parse(lambda: _swap(source, target, body, received))

    # --- ladder ----------------------------------------------------------------------------

    def _leg(self, base: Token, quote: Token, multiple: int) -> _Leg:
        key = (f"{base.symbol}/{quote.symbol}", multiple)
        with self._lock:
            cached = self._legs.get(key)
            if cached is not None and self._clock() - cached.fetched < self.settings.quote_ttl:
                return cached
            cost = self.settings.quote_notional * multiple
            buy = self.swap_quote(quote.symbol, base.symbol, cost)
            sell = self.swap_quote(base.symbol, quote.symbol, buy.out_amount)
            if buy.out_amount <= 0 or sell.out_amount <= 0:
                raise MarketDataError(f"empty Jupiter quote for {key[0]}", transient=True)
            leg = _Leg(buy.in_amount, buy.out_amount, sell.out_amount, buy.received_ts)
            self._legs[key] = leg
            return leg

    # --- HTTP ------------------------------------------------------------------------------

    def _parse[T](self, build: Callable[[], T]) -> T:
        try:
            return build()
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
            raise MarketDataError(
                f"malformed response from Jupiter: {exc}", transient=False
            ) from None

    def _get(
        self, source: Token, target: Token, units: int, *, exact_out: bool
    ) -> tuple[Json, datetime]:
        params = {"inputMint": source.mint, "outputMint": target.mint, "amount": str(units),
                  "swapMode": "ExactOut" if exact_out else "ExactIn",
                  "slippageBps": str(self.settings.slippage_bps)}  # fmt: skip
        last: MarketDataError | None = None
        for attempt in range(1, self._retry.max_attempts + 1):
            try:
                return self._get_once(params)
            except MarketDataError as error:
                if not error.transient or attempt == self._retry.max_attempts:
                    raise
                last = error
                self._sleep(min(self._retry.max_delay, self._retry.base_delay * 2 ** (attempt - 1)))
        raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover

    def _get_once(self, params: dict[str, str]) -> tuple[Json, datetime]:
        self._limiter.acquire()
        try:
            response = self._client.get(f"{self._base_url}{QUOTE_PATH}", params=params)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status != HTTPStatus.OK:
            transient = status == HTTPStatus.TOO_MANY_REQUESTS or status >= 500
            raise MarketDataError(f"Jupiter returned {status}: {_detail(response)}"[:300],
                                  transient=transient)  # fmt: skip
        try:
            return cast("Json", json.loads(response.content, parse_float=Decimal)), received
        except ValueError:
            raise MarketDataError("malformed response from Jupiter: not JSON",
                                  transient=False) from None  # fmt: skip


def _detail(response: httpx.Response) -> str:
    try:
        body = cast("Json", response.json())
    except ValueError:
        return response.text[:200]
    return str(body.get("errorCode") or body.get("error") or "")


def _units(value: object, what: str) -> int:
    text = str(value)
    if not text.isdigit():
        raise ValueError(f"{what} is not an integer amount: {value!r}")
    return int(text)


def _swap(source: Token, target: Token, body: Json, received: datetime) -> SwapQuote:
    if body["inputMint"] != source.mint or body["outputMint"] != target.mint:
        raise ValueError("quote mints do not match the request")
    impact = Decimal(str(body["priceImpactPct"]))
    if not impact.is_finite():
        raise ValueError("priceImpactPct is not finite")
    return SwapQuote(source, target, source.from_units(_units(body["inAmount"], "inAmount")),
                     target.from_units(_units(body["outAmount"], "outAmount")),
                     abs(impact) * _HUNDRED, received)  # fmt: skip


def _levels(legs: list[_Leg]) -> tuple[tuple[Level, ...], tuple[Level, ...]]:
    """Harga marginal antar-level; dipaksa monoton (konservatif) agar book selalu valid."""
    asks: list[Level] = []
    bids: list[Level] = []
    previous = _Leg(Decimal(0), Decimal(0), Decimal(0), legs[0].fetched)
    for leg in legs:
        qty = leg.qty - previous.qty
        if qty <= 0:
            continue
        ask = (leg.cost - previous.cost) / qty
        bid = (leg.proceeds - previous.proceeds) / qty
        asks.append((max(ask, asks[-1][0]) if asks else ask, qty))
        bids.append((min(bid, bids[-1][0]) if bids else bid, qty))
        previous = leg
    return tuple(asks), tuple(bids)
