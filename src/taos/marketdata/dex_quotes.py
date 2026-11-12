"""Sumber data DEX berbasis quote swap (F7): dipakai bersama Jupiter (Solana) dan Uniswap v3 (EVM).

Subkelas hanya menyediakan `_swap_quote` (satu quote segar lewat jalur budget tertentu). Sisanya
sama untuk semua chain:
- harga dan book sintetis, untuk `BASE/QUOTE` dan ukuran acuan N (token quote): level k = quote
  beli ExactIn `N x m_k` QUOTE -> q_k BASE, lalu quote jual ExactIn q_k BASE -> p_k QUOTE.
  Ask = harga marginal biaya beli antar-level, bid = harga marginal hasil jual;
- `quote()` (feed harga + feed guardian) memakai jalur feed: boleh menunggu slot, di luar lock
  cache. Book tambahan dan quote fill (`swap_quote`) memakai jalur order yang dipanggil di bawah
  `oms.lock`: tidak pernah menunggu dan tidak di-retry; slot habis atau 429 = `RateBudgetError`.
  Venue membaca harga acuan lewat `cached_quote()` (tanpa jaringan). Lihat `dex_budget.py`;
- stempel waktu quote = waktu terima leg yang LEBIH TUA: harga gabungan hanya sesegar bagian
  tertuanya, jadi R4/guardian tidak pernah melihatnya lebih muda;
- candle tidak ada di DEX: diteruskan ke sumber acuan (Binance publik) memakai simbol `reference`
  token base lalu diberi label venue/simbol TAOS. Harga eksekusi selalu dari quote DEX.

Keterbatasan yang disengaja (review #132 M2/M3): bid adalah quote jual round-trip (stop guardian
terpicu ~setengah spread lebih awal: konservatif) dan kedalaman book = ukuran ladder, bukan
kedalaman pool (R13 membatasi order ke `max_book_share_pct` x ladder).
"""

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from taos.domain.onchain import Token
from taos.domain.types import Candle, Level, MarketRules, OrderBook, PriceQuote
from taos.marketdata.dex_budget import DexBudget, RateLane, lanes
from taos.marketdata.source import MarketDataError

_log = logging.getLogger("taos.marketdata")


class UnknownSymbolError(MarketDataError, KeyError):
    """Simbol/token tidak ada di registry venue: tidak pernah dikirim ke DEX."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)

    def __str__(self) -> str:
        return str(self.args[0])


class RateBudgetError(MarketDataError):
    """Jalur order tidak punya slot (atau penyedia menjawab 429): quote tidak didapat, tidak ada
    swap yang terjadi. Selalu transient; pemanggil di bawah `oms.lock` tidak menunggu."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=True)


class ReferenceSource(Protocol):
    """Pasar acuan (Binance publik): candle untuk strategi/ATR, harga token native untuk fee."""

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]: ...

    def quote(self, symbol: str) -> PriceQuote: ...


CandleSource = ReferenceSource  # nama lama


@dataclass(frozen=True)
class LadderSettings:
    quote_notional: Decimal = Decimal(500)
    book_multiples: tuple[int, ...] = (1,)
    quote_ttl: timedelta = timedelta(seconds=10)
    min_notional: Decimal = Decimal(1)
    # Umur maks quote ter-cache yang dipakai venue/book tanpa jaringan (= risk.max_price_age_s).
    max_quote_age: timedelta = timedelta(seconds=15)


@dataclass(frozen=True)
class SwapQuote:
    """Quote untuk satu swap, jumlah dalam token (bukan unit).

    `network_fee`: fee jaringan dalam token native (ETH) bila sumber menghitungnya per quote
    (EVM: gas); None = venue memakai fee tetap (Solana: lamport dasar + prioritas).
    """

    input: Token
    output: Token
    in_amount: Decimal
    out_amount: Decimal
    price_impact_pct: Decimal  # persen
    received_ts: datetime
    network_fee: Decimal | None = None
    fee_tier: int | None = None  # EVM: tier pool Uniswap v3 terpilih


@dataclass(frozen=True)
class _Leg:
    """Satu level ladder: beli `cost` QUOTE -> `qty` BASE, jual `qty` BASE -> `proceeds`."""

    cost: Decimal
    qty: Decimal
    proceeds: Decimal
    fetched: datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class SourceTiming:
    """Jam dan tidur yang diinjeksi test."""

    clock: Callable[[], datetime] = utcnow
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic


class QuoteLadderSource:
    """MarketDataSource DEX: quote/book/candle/aturan dari `_swap_quote` subkelas."""

    venue = "dex"
    label = "DEX"
    native_name = "native token"

    def __init__(  # noqa: PLR0913 - registry, acuan, setelan, budget, id native, waktu
        self,
        tokens: Mapping[str, Token],
        reference: ReferenceSource,
        settings: LadderSettings,
        *,
        budget: DexBudget,
        native_id: str,
        timing: SourceTiming,
    ) -> None:
        self.tokens = dict(tokens)
        self.reference = reference
        self.settings = settings
        self._clock = timing.clock
        self._sleep = timing.sleep
        self._native_id = native_id
        self._feed_lane, self._order_lane = lanes(budget, timing.monotonic, timing.sleep)
        self._legs: dict[tuple[str, int], _Leg] = {}
        # Hanya melindungi dict cache; tidak pernah dipegang selama I/O atau tidur.
        self._cache_lock = threading.Lock()
        # Hanya thread feed (harga + guardian) yang mengambilnya: mereka menunggu quote yang sama,
        # jadi satu yang mengambil dan yang lain memakai hasilnya. Venue/OMS tidak memakainya.
        self._feed_fetch = threading.Lock()
        # Harga native terakhir dari pasar acuan (B56): dibaca tanpa jaringan di bawah `oms.lock`
        # (`cached_native_price`), dihangatkan jalur feed (`quote`, di luar lock).
        self._native: tuple[Decimal, datetime] | None = None

    def _swap_quote(  # noqa: PLR0913 - satu permintaan quote: arah, jumlah, jalur
        self,
        input_symbol: str,
        output_symbol: str,
        amount: Decimal,
        *,
        exact_out: bool = False,
        lane: RateLane,
        blocking: bool,
    ) -> SwapQuote:  # pragma: no cover - diimplementasikan subkelas
        raise NotImplementedError

    # --- MarketDataSource ------------------------------------------------------------------

    def quote(self, symbol: str) -> PriceQuote:
        """Jalur feed: dari cache bila masih dalam TTL, selain itu diambil (boleh menunggu)."""
        base, quote = self.pair(symbol)
        key = _key(base, quote, self.settings.book_multiples[0])
        leg = self._cached(key, self.settings.quote_ttl)
        if leg is None:
            with self._feed_fetch:
                leg = self._cached(key, self.settings.quote_ttl) or self._fetch_leg(
                    key, base, quote, lane=self._feed_lane, blocking=True
                )
        self._warm_native(base, quote)
        return self._price(symbol, leg)

    def cached_quote(self, symbol: str) -> PriceQuote | None:
        """Quote terakhir bila umurnya <= `max_quote_age`; tanpa jaringan (aman di `oms.lock`)."""
        base, quote = self.pair(symbol)
        key = _key(base, quote, self.settings.book_multiples[0])
        leg = self._cached(key, self.settings.max_quote_age)
        return None if leg is None else self._price(symbol, leg)

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        """Level pertama dari cache feed; level tambahan lewat jalur order (gagal cepat)."""
        base, quote = self.pair(symbol)
        multiples = self.settings.book_multiples[: max(depth, 1)]
        legs = [self._book_leg(base, quote, m, first=i == 0) for i, m in enumerate(multiples)]
        oldest = min(leg.fetched for leg in legs)
        asks, bids = _levels(legs)
        return OrderBook(self.venue, symbol, bids, asks, oldest, oldest)

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        base, _quote = self.pair(symbol)
        if base.reference is None:
            raise UnknownSymbolError(f"{base.symbol} has no reference symbol for candles")
        rows = self.reference.candles(base.reference, timeframe, since=since, limit=limit)
        return [replace(c, venue=self.venue, symbol=symbol) for c in rows]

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

    @property
    def native_token(self) -> Token | None:
        """Token pembayar fee jaringan di registry (SOL / WETH), None bila tidak terdaftar."""
        return next((t for t in self.tokens.values() if t.mint == self._native_id), None)

    def native_price(self) -> Decimal:
        """Harga token native dalam dolar dari pasar acuan (bid), untuk menilai fee jaringan."""
        native = self.native_token
        if native is None or native.reference is None:
            raise UnknownSymbolError(
                f"native {self.native_name} with a reference symbol must be registered"
            )
        price = self.reference.quote(native.reference).bid
        with self._cache_lock:
            self._native = (price, self._clock())
        return price

    def cached_native_price(self) -> Decimal | None:
        """Harga native terakhir bila umurnya <= `max_quote_age`; TANPA jaringan (aman di
        `oms.lock`). None = belum ada / basi: pemanggil menahan nilai, tidak menebak."""
        with self._cache_lock:
            cached = self._native
        if cached is None or self._clock() - cached[1] > self.settings.max_quote_age:
            return None
        return cached[0]

    def _warm_native(self, base: Token, quote: Token) -> None:
        """Jalur feed: segarkan harga native (paling sering tiap setengah `max_quote_age`) untuk
        pasangan yang fee-nya butuh harga native. Gagal = cache dibiarkan (dicoba lagi nanti)."""
        native = self.native_token
        if native is None or native.reference is None or native.mint in {base.mint, quote.mint}:
            return
        with self._cache_lock:
            cached = self._native
        if cached is not None and self._clock() - cached[1] <= self.settings.max_quote_age / 2:
            return
        try:
            self.native_price()
        except Exception as exc:  # harga feed tetap dilayani; fee menunggu (tertunda)
            _log.warning("native price refresh failed: %s", exc)

    # --- ladder ----------------------------------------------------------------------------

    def _cached(self, key: tuple[str, int], max_age: timedelta) -> _Leg | None:
        with self._cache_lock:
            leg = self._legs.get(key)
        if leg is None or self._clock() - leg.fetched > max_age:
            return None
        return leg

    def _book_leg(self, base: Token, quote: Token, multiple: int, *, first: bool) -> _Leg:
        key = _key(base, quote, multiple)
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
            raise MarketDataError(f"empty {self.label} quote for {key[0]}", transient=True)
        # Disengaja: stempel = leg yang lebih tua (H1b), bukan waktu selesai.
        fetched = min(buy.received_ts, sell.received_ts)
        leg = _Leg(buy.in_amount, buy.out_amount, sell.out_amount, fetched)
        with self._cache_lock:
            self._legs[key] = leg
        return leg

    def _price(self, symbol: str, leg: _Leg) -> PriceQuote:
        bid, ask = leg.proceeds / leg.qty, leg.cost / leg.qty
        if bid > ask:
            raise MarketDataError(f"crossed {self.label} quote for {symbol}", transient=True)
        return PriceQuote(self.venue, symbol, bid, ask, (bid + ask) / 2, leg.fetched, leg.fetched)


def _key(base: Token, quote: Token, multiple: int) -> tuple[str, int]:
    return (f"{base.symbol}/{quote.symbol}", multiple)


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
