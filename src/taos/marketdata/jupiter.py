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

Batas laju (review #132 H1): lite-api gratis ~5 permintaan / 10 s per IP, dibagi dua jalur di
`jupiter_budget.py`. `quote()` (feed harga + feed guardian) memakai jalur feed: boleh menunggu
slot, di luar lock cache. Book tambahan dan quote fill (`swap_quote`) memakai jalur order yang
dipanggil di bawah `oms.lock`: tidak pernah menunggu dan tidak di-retry; slot habis atau 429 =
`RateBudgetError` (transient, permintaan/swap tidak terjadi). Venue membaca harga acuan lewat
`cached_quote()` (tanpa jaringan). Validasi config memastikan kebutuhan feed muat di jalurnya:
satu simbol per venue, `quote_ttl_s` >= 10, book satu level.

Stempel waktu quote = waktu terima leg yang LEBIH TUA (leg beli, diambil lebih dulu): harga
gabungan hanya sesegar bagian tertuanya, jadi R4/guardian tidak pernah melihatnya lebih muda.

Keterbatasan yang disengaja (review #132 M2/M3):
- bid adalah quote jual dari qty hasil beli (round-trip), jadi spread bid/ask = biaya round-trip
  route. Stop guardian (bid <= stop) karena itu terpicu kira-kira setengah spread itu lebih awal
  dibanding harga tengah: konservatif;
- kedalaman book sintetis = ukuran ladder (`quote_notional` x kelipatan), bukan kedalaman pool,
  jadi R13 membatasi order ke `max_book_share_pct` x ladder walau pool jauh lebih dalam.

Candle tidak ada di Jupiter: diteruskan ke sumber acuan (Binance publik) memakai simbol
`reference` token base (mis. SOL/USDT untuk SOL/USDC) lalu diberi label venue/simbol TAOS.
Selisih USDT/USDC diabaikan (keduanya stablecoin dolar); harga eksekusi selalu dari Jupiter.
"""

import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from typing import Protocol, cast

import httpx

from taos.domain.onchain import NATIVE_SOL_MINT, Token
from taos.domain.types import Candle, Level, MarketRules, OrderBook, PriceQuote
from taos.llm.retry import RetryPolicy
from taos.marketdata.jupiter_budget import (
    FEED_LANE_CALLS,
    ORDER_LANE_CALLS,
    RATE_WINDOW_S,
    LaneExhaustedError,
    RateLane,
)
from taos.marketdata.source import MarketDataError

DEFAULT_BASE_URL = "https://lite-api.jup.ag"
QUOTE_PATH = "/swap/v1/quote"
VENUE = "jupiter"
_HUNDRED = Decimal(100)

Json = dict[str, object]


class UnknownSymbolError(MarketDataError, KeyError):
    """Simbol/token tidak ada di registry venue: tidak pernah dikirim ke Jupiter."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)

    def __str__(self) -> str:
        return str(self.args[0])


class RateBudgetError(MarketDataError):
    """Jalur order tidak punya slot (atau Jupiter menjawab 429): quote tidak didapat, tidak ada
    swap yang terjadi. Selalu transient; pemanggil di bawah `oms.lock` tidak menunggu."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=True)


class ReferenceSource(Protocol):
    """Pasar acuan (Binance publik): candle untuk strategi/ATR, harga SOL untuk fee jaringan."""

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...

    def quote(self, symbol: str) -> PriceQuote: ...


CandleSource = ReferenceSource  # nama lama


@dataclass(frozen=True)
class JupiterSettings:
    quote_notional: Decimal = Decimal(500)
    book_multiples: tuple[int, ...] = (1,)
    quote_ttl: timedelta = timedelta(seconds=10)
    slippage_bps: int = 50
    min_notional: Decimal = Decimal(1)
    # Umur maks quote ter-cache yang dipakai venue/book tanpa jaringan (= risk.max_price_age_s).
    max_quote_age: timedelta = timedelta(seconds=15)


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
class LiveSwapQuote:
    """Quote ExactIn untuk swap live (F7-3): body mentah diteruskan apa adanya ke `/swap`.

    `raw` adalah teks JSON respons, bukan dict: angka seperti `timeTaken` tidak boleh melewati
    float atau berubah bentuk saat diserialisasi ulang (aturan #3)."""

    quote: SwapQuote
    raw: str
    in_units: int
    min_out_units: int  # `otherAmountThreshold`: batas yang dipakai route dan konteks signer


@dataclass(frozen=True)
class _Leg:
    """Satu level ladder: beli `cost` QUOTE -> `qty` BASE, jual `qty` BASE -> `proceeds`."""

    cost: Decimal
    qty: Decimal
    proceeds: Decimal
    fetched: datetime


def _utcnow() -> datetime:
    return datetime.now(UTC)


class JupiterQuoteSource:
    venue = VENUE

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        tokens: Mapping[str, Token],
        reference: ReferenceSource,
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
        self._feed_lane = RateLane(FEED_LANE_CALLS, RATE_WINDOW_S, monotonic, sleep)
        self._order_lane = RateLane(ORDER_LANE_CALLS, RATE_WINDOW_S, monotonic, sleep)
        self._legs: dict[tuple[str, int], _Leg] = {}
        # Hanya melindungi dict cache; tidak pernah dipegang selama I/O atau tidur.
        self._cache_lock = threading.Lock()
        # Hanya thread feed (harga + guardian) yang mengambilnya: mereka menunggu quote yang sama,
        # jadi satu yang mengambil dan yang lain memakai hasilnya. Venue/OMS tidak memakainya.
        self._feed_fetch = threading.Lock()

    # --- MarketDataSource ------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        """Jalur feed: dari cache bila masih dalam TTL, selain itu diambil (boleh menunggu)."""
        base, quote = self.pair(symbol)
        key = self._key(base, quote, self.settings.book_multiples[0])
        leg = self._cached(key, self.settings.quote_ttl)
        if leg is None:
            with self._feed_fetch:
                leg = self._cached(key, self.settings.quote_ttl) or self._fetch_leg(
                    key, base, quote, lane=self._feed_lane, blocking=True
                )
        return _price(symbol, leg)

    def cached_quote(self, symbol: str) -> PriceQuote | None:
        """Quote terakhir bila umurnya <= `max_quote_age`; tanpa jaringan (aman di `oms.lock`)."""
        base, quote = self.pair(symbol)
        key = self._key(base, quote, self.settings.book_multiples[0])
        leg = self._cached(key, self.settings.max_quote_age)
        return None if leg is None else _price(symbol, leg)

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        """Level pertama dari cache feed; level tambahan lewat jalur order (gagal cepat)."""
        base, quote = self.pair(symbol)
        multiples = self.settings.book_multiples[: max(depth, 1)]
        legs = [self._book_leg(base, quote, m, first=i == 0) for i, m in enumerate(multiples)]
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
        """Quote segar untuk satu swap lewat jalur order: tidak menunggu, tidak di-retry."""
        return self._swap_quote(input_symbol, output_symbol, amount, exact_out=exact_out,
                                lane=self._order_lane, blocking=False)  # fmt: skip

    def live_swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, dexes: str
    ) -> LiveSwapQuote:
        """Quote ExactIn untuk swap live lewat jalur order (tidak menunggu), AMM dipin `dexes`.

        Tanpa platform fee: signer menolak route dengan fee platform (docs/signer-solana.md)."""
        source, target = self.tokens[input_symbol], self.tokens[output_symbol]
        units = source.to_units(amount)
        if units <= 0:
            raise MarketDataError("swap amount is below one on-chain unit", transient=False)
        params = {"inputMint": source.mint, "outputMint": target.mint, "amount": str(units),
                  "swapMode": "ExactIn", "slippageBps": str(self.settings.slippage_bps),
                  "dexes": dexes}  # fmt: skip
        self._acquire_order_slot()
        body, received, raw = self._get_raw(params)
        return self._parse(lambda: _live(source, target, body, received, raw, units=units))

    def order_slot(self) -> None:
        """Satu slot jalur order untuk permintaan Jupiter lain (POST `/swap`); gagal cepat."""
        self._acquire_order_slot()

    def _acquire_order_slot(self) -> None:
        try:
            self._order_lane.acquire(blocking=False)
        except LaneExhaustedError as exc:
            raise RateBudgetError(str(exc)) from None

    def _get_raw(self, params: dict[str, str]) -> tuple[Json, datetime, str]:
        try:
            response = self._client.get(f"{self._base_url}{QUOTE_PATH}", params=params)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise RateBudgetError("Jupiter returned 429 (rate limited)")
        if status != HTTPStatus.OK:
            raise MarketDataError(f"Jupiter returned {status}: {_detail(response)}"[:300],
                                  transient=status >= 500)  # fmt: skip
        try:
            body = json.loads(response.content, parse_float=Decimal)
        except ValueError:
            raise MarketDataError("malformed response from Jupiter: not JSON",
                                  transient=False) from None  # fmt: skip
        return cast("Json", body), self._clock(), response.text

    def sol_price(self) -> Decimal:
        """Harga SOL dalam dolar dari pasar acuan (bid), untuk menilai fee jaringan."""
        sol = next((t for t in self.tokens.values() if t.mint == NATIVE_SOL_MINT), None)
        if sol is None or sol.reference is None:
            raise UnknownSymbolError("native SOL with a reference symbol must be registered")
        return self.reference.quote(sol.reference).bid

    # --- ladder ----------------------------------------------------------------------------

    @staticmethod
    def _key(base: Token, quote: Token, multiple: int) -> tuple[str, int]:
        return (f"{base.symbol}/{quote.symbol}", multiple)

    def _cached(self, key: tuple[str, int], max_age: timedelta) -> _Leg | None:
        with self._cache_lock:
            leg = self._legs.get(key)
        if leg is None or self._clock() - leg.fetched > max_age:
            return None
        return leg

    def _book_leg(self, base: Token, quote: Token, multiple: int, *, first: bool) -> _Leg:
        key = self._key(base, quote, multiple)
        # Level pertama dipelihara feed; umurnya dinilai R7/R13 lewat `source_ts` book.
        leg = self._cached(key, self.settings.max_quote_age if first else self.settings.quote_ttl)
        return leg or self._fetch_leg(key, base, quote, lane=self._order_lane, blocking=False)

    def _fetch_leg(
        self, key: tuple[str, int], base: Token, quote: Token, *, lane: RateLane, blocking: bool
    ) -> _Leg:
        cost = self.settings.quote_notional * key[1]
        buy = self._swap_quote(quote.symbol, base.symbol, cost, lane=lane, blocking=blocking)
        sell = self._swap_quote(base.symbol, quote.symbol, buy.out_amount, lane=lane,
                                blocking=blocking)  # fmt: skip
        if buy.out_amount <= 0 or sell.out_amount <= 0:
            raise MarketDataError(f"empty Jupiter quote for {key[0]}", transient=True)
        # Disengaja: stempel = leg yang lebih tua (H1b), bukan waktu selesai.
        fetched = min(buy.received_ts, sell.received_ts)
        leg = _Leg(buy.in_amount, buy.out_amount, sell.out_amount, fetched)
        with self._cache_lock:
            self._legs[key] = leg
        return leg

    def _swap_quote(  # noqa: PLR0913 - satu permintaan quote: arah, jumlah, jalur
        self,
        input_symbol: str,
        output_symbol: str,
        amount: Decimal,
        *,
        exact_out: bool = False,
        lane: RateLane,
        blocking: bool,
    ) -> SwapQuote:
        source, target = self.tokens[input_symbol], self.tokens[output_symbol]
        units = (target if exact_out else source).to_units(amount)
        if units <= 0:
            raise MarketDataError("swap amount is below one on-chain unit", transient=False)
        params = {"inputMint": source.mint, "outputMint": target.mint, "amount": str(units),
                  "swapMode": "ExactOut" if exact_out else "ExactIn",
                  "slippageBps": str(self.settings.slippage_bps)}  # fmt: skip
        body, received = self._get(params, lane=lane, blocking=blocking)
        return self._parse(lambda: _swap(source, target, body, received))

    # --- HTTP ------------------------------------------------------------------------------

    def _parse[T](self, build: Callable[[], T]) -> T:
        try:
            return build()
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
            raise MarketDataError(
                f"malformed response from Jupiter: {exc}", transient=False
            ) from None

    def _get(
        self, params: dict[str, str], *, lane: RateLane, blocking: bool
    ) -> tuple[Json, datetime]:
        # Jalur non-blocking (di bawah oms.lock) tidak pernah tidur: satu percobaan saja.
        attempts = self._retry.max_attempts if blocking else 1
        last: MarketDataError | None = None
        for attempt in range(1, attempts + 1):
            try:
                return self._get_once(params, lane=lane, blocking=blocking)
            except MarketDataError as error:
                if not error.transient or attempt == attempts:
                    raise
                last = error
                self._sleep(min(self._retry.max_delay, self._retry.base_delay * 2 ** (attempt - 1)))
        raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover

    def _get_once(
        self, params: dict[str, str], *, lane: RateLane, blocking: bool
    ) -> tuple[Json, datetime]:
        try:
            lane.acquire(blocking=blocking)
        except LaneExhaustedError as exc:
            raise RateBudgetError(str(exc)) from None
        try:
            response = self._client.get(f"{self._base_url}{QUOTE_PATH}", params=params)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS and not blocking:
            raise RateBudgetError("Jupiter returned 429 (rate limited)")
        if status != HTTPStatus.OK:
            transient = status == HTTPStatus.TOO_MANY_REQUESTS or status >= 500
            raise MarketDataError(f"Jupiter returned {status}: {_detail(response)}"[:300],
                                  transient=transient)  # fmt: skip
        try:
            return cast("Json", json.loads(response.content, parse_float=Decimal)), received
        except ValueError:
            raise MarketDataError("malformed response from Jupiter: not JSON",
                                  transient=False) from None  # fmt: skip


def _price(symbol: str, leg: _Leg) -> PriceQuote:
    bid, ask = leg.proceeds / leg.qty, leg.cost / leg.qty
    if bid > ask:
        raise MarketDataError(f"crossed Jupiter quote for {symbol}", transient=True)
    return PriceQuote(VENUE, symbol, bid, ask, (bid + ask) / 2, leg.fetched, leg.fetched)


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


def _live(  # noqa: PLR0913 - satu respons quote dan permintaannya
    source: Token, target: Token, body: Json, received: datetime, raw: str, *, units: int
) -> LiveSwapQuote:
    quote = _swap(source, target, body, received)
    if body.get("swapMode") != "ExactIn" or _units(body["inAmount"], "inAmount") != units:
        raise ValueError("live quote is not ExactIn for the requested amount")
    if body.get("platformFee") is not None:
        raise ValueError("live quote carries a platform fee")
    return LiveSwapQuote(quote, raw, units, _units(body["otherAmountThreshold"],
                                                   "otherAmountThreshold"))  # fmt: skip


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
