"""Codec stream WebSocket publik -> `PriceQuote` (B51, FR-MD-01). Tanpa kunci, tanpa float.

Bentuk payload diverifikasi read-only dari stream nyata (11 Nov 2026):

- Binance spot, combined stream `/stream?streams=<s>@bookTicker/<s>@ticker` membungkus pesan
  sebagai `{"stream": ..., "data": ...}`. `bookTicker` (`{"u","s","b","B","a","A"}`) real-time
  tetapi **tanpa timestamp**; `24hrTicker` (~1 detik) membawa waktu event bursa `E` (ms) plus
  `b`/`a`. Umur quote selalu dihitung dari `E` terakhir: bookTicker yang tiba belakangan (mis.
  buffer setelah jaringan macet) tidak pernah tampak lebih segar dari jam bursa (fail-closed).
  `stream.binance.com` terkena pembajakan DNS di sebagian jaringan Indonesia (sertifikat tidak
  cocok), jadi bawaannya endpoint khusus data pasar `data-stream.binance.vision`.
- Hyperliquid `{"method":"subscribe","subscription":{"type":"bbo","coin":C}}` ->
  `{"channel":"bbo","data":{"coin","time","bbo":[bid|null, ask|null]}}`, level `{"px","sz","n"}`.
  Server memutus koneksi yang diam 60 detik, jadi klien mengirim `{"method":"ping"}`.

Semua cacat (JSON rusak, angka bukan string, NaN, bid > ask, ...) menjadi `ValueError` sehingga
klien cukup melewati pesan itu.
"""

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol, cast

from taos.domain.types import PriceQuote
from taos.marketdata.binance_public import to_venue_symbol
from taos.marketdata.hyperliquid_public import coin_of

BINANCE_STREAM_URL = "wss://data-stream.binance.vision"
BINANCE_TESTNET_STREAM_URL = "wss://stream.testnet.binance.vision"
HL_STREAM_URL = "wss://api.hyperliquid.xyz/ws"
HL_TESTNET_STREAM_URL = "wss://api.hyperliquid-testnet.xyz/ws"
STREAM_VENUES = frozenset({"binance", "hyperliquid"})

Json = dict[str, object]


class StreamCodec(Protocol):
    venue: str

    @property
    def url(self) -> str: ...

    @property
    def keepalive(self) -> str | None: ...

    def subscriptions(self) -> tuple[str, ...]: ...

    def reset(self) -> None: ...

    def parse(self, raw: str | bytes, received: datetime) -> list[PriceQuote]: ...


def _reject_constant(name: str) -> object:
    raise ValueError(f"non-finite number {name} in stream message")


def load_message(raw: str | bytes) -> Json:
    if not isinstance(raw, str):
        raise ValueError("binary frame is not expected on this stream")
    # parse_float=Decimal: angka JSON tidak pernah lewat float walau nantinya ditolak.
    body = json.loads(raw, parse_float=Decimal, parse_constant=_reject_constant)
    if not isinstance(body, dict):
        raise ValueError("stream message is not a JSON object")
    return cast("Json", body)


def _obj(value: object, what: str) -> Json:
    if not isinstance(value, dict):
        raise ValueError(f"{what} is not an object")
    return cast("Json", value)


def price(value: object, what: str) -> Decimal:
    # Bursa mengirim harga sebagai string; angka JSON telanjang dianggap cacat (bisa saja float).
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a decimal string, got {type(value).__name__}")
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{what} is not a decimal: {value[:40]!r}") from None
    if not parsed.is_finite() or parsed <= 0:
        raise ValueError(f"{what} must be finite and > 0")
    return parsed


def exchange_time(value: object, what: str) -> datetime:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{what} must be a positive integer of milliseconds")
    return datetime.fromtimestamp(value / 1000, tz=UTC)


def _quote(venue: str, symbol: str, book: tuple[Decimal, Decimal], *, source_ts: datetime,
           received: datetime) -> PriceQuote:  # fmt: skip
    # last = mid, sama dengan sumber REST; PriceQuote menolak bid > ask (ValueError).
    bid, ask = book
    return PriceQuote(venue, symbol, bid, ask, (bid + ask) / 2, source_ts, received)


class BinanceBookTickerCodec:
    venue = "binance"

    def __init__(self, symbols: Iterable[str], base_url: str) -> None:
        self._symbols = {to_venue_symbol(s): s for s in symbols}
        self._base = base_url.rstrip("/")
        self._anchor: dict[str, datetime] = {}

    @property
    def url(self) -> str:
        streams = "/".join(f"{v.lower()}@bookTicker/{v.lower()}@ticker" for v in self._symbols)
        return f"{self._base}/stream?streams={streams}"

    @property
    def keepalive(self) -> str | None:
        return None  # server Binance yang mengirim ping; pong dijawab library websockets

    def subscriptions(self) -> tuple[str, ...]:
        return ()  # langganan lewat URL combined stream

    def reset(self) -> None:
        self._anchor.clear()

    def parse(self, raw: str | bytes, received: datetime) -> list[PriceQuote]:
        body = load_message(raw)
        stream = body.get("stream")
        if not isinstance(stream, str):
            raise ValueError("combined stream message without 'stream'")
        data = _obj(body.get("data"), "data")
        symbol = self._symbols.get(str(data.get("s")))
        if symbol is None:
            return []
        bid, ask = price(data.get("b"), "b"), price(data.get("a"), "a")
        if stream.endswith("@ticker"):
            event = exchange_time(data.get("E"), "E")
            last = self._anchor.get(symbol)
            if last is not None and event < last:
                return []  # urutan terbalik: jangan mundurkan jam
            self._anchor[symbol] = event
        elif not stream.endswith("@bookTicker"):
            return []
        anchor = self._anchor.get(symbol)
        if anchor is None:
            return []  # belum ada jam bursa: tidak ada harga (fail-closed)
        return [_quote(self.venue, symbol, (bid, ask), source_ts=anchor, received=received)]


class HyperliquidBboCodec:
    venue = "hyperliquid"

    def __init__(self, symbols: Iterable[str], url: str) -> None:
        self._coins = {coin_of(s): s for s in symbols}
        self._url = url
        self._last: dict[str, datetime] = {}

    @property
    def url(self) -> str:
        return self._url

    @property
    def keepalive(self) -> str | None:
        return json.dumps({"method": "ping"})

    def subscriptions(self) -> tuple[str, ...]:
        return tuple(
            json.dumps({"method": "subscribe", "subscription": {"type": "bbo", "coin": coin}})
            for coin in self._coins
        )

    def reset(self) -> None:
        self._last.clear()

    def parse(self, raw: str | bytes, received: datetime) -> list[PriceQuote]:
        body = load_message(raw)
        channel = body.get("channel")
        if channel == "error":
            raise ValueError(f"exchange error: {str(body.get('data'))[:200]}")
        if channel != "bbo":
            return []  # subscriptionResponse, pong
        data = _obj(body.get("data"), "data")
        symbol = self._coins.get(str(data.get("coin")))
        if symbol is None:
            return []
        source_ts = exchange_time(data.get("time"), "time")
        levels = data.get("bbo")
        if not isinstance(levels, list) or len(cast("list[object]", levels)) != 2:
            raise ValueError("bbo must be [bid, ask]")
        bid_level, ask_level = cast("list[object]", levels)
        if bid_level is None or ask_level is None:
            return []  # buku satu sisi: tidak ada harga dua arah
        bid = price(_obj(bid_level, "bid").get("px"), "bid px")
        ask = price(_obj(ask_level, "ask").get("px"), "ask px")
        last = self._last.get(symbol)
        if last is not None and source_ts < last:
            return []
        self._last[symbol] = source_ts
        return [_quote(self.venue, symbol, (bid, ask), source_ts=source_ts, received=received)]


def stream_codec(
    venue: str, symbols: Iterable[str], *, testnet: bool, url: str | None
) -> StreamCodec | None:
    """Codec stream untuk venue sumber data, atau None bila venue belum punya stream."""
    wanted = tuple(dict.fromkeys(symbols))
    if not wanted:
        return None
    if venue == "binance":
        default = BINANCE_TESTNET_STREAM_URL if testnet else BINANCE_STREAM_URL
        return BinanceBookTickerCodec(wanted, url or default)
    if venue == "hyperliquid":
        default = HL_TESTNET_STREAM_URL if testnet else HL_STREAM_URL
        return HyperliquidBboCodec(wanted, url or default)
    return None
