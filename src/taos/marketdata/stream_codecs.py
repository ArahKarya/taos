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
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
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
# Jaringan REST yang dikenali -> URL stream jaringan yang sama (M2). REST lain (mirror) tidak
# bisa dipastikan jaringannya, jadi hanya memakai stream bila operator menyebut URL-nya.
_STREAM_FOR_REST: dict[str, dict[str, str]] = {
    "binance": {
        "https://data-api.binance.vision": BINANCE_STREAM_URL,
        "https://api.binance.com": BINANCE_STREAM_URL,
        "https://testnet.binance.vision": BINANCE_TESTNET_STREAM_URL,
    },
    "hyperliquid": {
        "https://api.hyperliquid.xyz": HL_STREAM_URL,
        "https://api.hyperliquid-testnet.xyz": HL_TESTNET_STREAM_URL,
    },
}
# Toleransi jam bursa di depan jam lokal; lebih dari ini = timestamp tidak dipercaya (H1).
MAX_FUTURE_SKEW = timedelta(seconds=2)
MIN_EXCHANGE_MS = 1_500_000_000_000  # 2017-07: lebih tua = bukan waktu event yang wajar
MAX_EXCHANGE_MS = 4_102_444_800_000  # 2100-01-01
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_JSON_DEPTH = 32  # pesan stream yang sah hanya bersarang beberapa tingkat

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


def _too_deep(raw: str) -> bool:
    """Batas kedalaman eksplisit: Python 3.14 tidak lagi melempar RecursionError untuk JSON
    bersarang dalam, jadi penolakan tidak boleh bergantung pada parser. Kurung di dalam string
    tidak dihitung."""
    depth = 0
    in_string = escaped = False
    for char in raw:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return True
        elif char in "]}":
            depth -= 1
    return False


def load_message(raw: str | bytes) -> Json:
    if not isinstance(raw, str):
        raise ValueError("binary frame is not expected on this stream")
    if _too_deep(raw):
        raise ValueError("stream message is nested too deeply")
    try:
        # parse_float=Decimal: angka JSON tidak pernah lewat float walau nantinya ditolak.
        body = json.loads(raw, parse_float=Decimal, parse_constant=_reject_constant)
    except RecursionError:
        raise ValueError("stream message is nested too deeply") from None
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


def exchange_time(value: object, what: str, received: datetime) -> datetime:
    """Waktu bursa (ms) tanpa float, dibatasi rentang wajar dan tidak boleh di masa depan.

    Timestamp masa depan ditolak sebelum jangkar/urutan codec diperbarui (H1): satu pesan
    bertanggal jauh ke depan tidak boleh membuat harga beku tampak segar selamanya.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be an integer of milliseconds")
    if not MIN_EXCHANGE_MS <= value <= MAX_EXCHANGE_MS:
        raise ValueError(f"{what} out of range: {str(value)[:24]}")
    try:
        stamp = _EPOCH + timedelta(milliseconds=value)
    except (OverflowError, OSError):
        raise ValueError(f"{what} out of range") from None
    if stamp > received + MAX_FUTURE_SKEW:
        raise ValueError(f"{what} is in the future ({stamp.isoformat()} > received)")
    return stamp


def _quote(venue: str, symbol: str, book: tuple[Decimal, Decimal], *, source_ts: datetime,
           received: datetime) -> PriceQuote:  # fmt: skip
    # last = mid, sama dengan sumber REST; PriceQuote menolak bid > ask (ValueError).
    bid, ask = book
    return PriceQuote(venue, symbol, bid, ask, (bid + ask) / 2, source_ts, received)


class BinanceBookTickerCodec:
    venue = "binance"

    def __init__(self, symbols: Iterable[str], base_url: str) -> None:
        self._symbols = _unique_keys(symbols, to_venue_symbol)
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
            event = exchange_time(data.get("E"), "E", received)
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
        self._coins = _unique_keys(symbols, coin_of)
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
        source_ts = exchange_time(data.get("time"), "time", received)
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


def _unique_keys(symbols: Iterable[str], key: Callable[[str], str]) -> dict[str, str]:
    keyed: dict[str, str] = {}
    for symbol in dict.fromkeys(symbols):
        stream_key = key(symbol)
        if stream_key in keyed:
            raise ValueError(f"{keyed[stream_key]!r} and {symbol!r} map to the same stream"
                             f" {stream_key!r}")  # fmt: skip
        keyed[stream_key] = symbol
    return keyed


def stream_url_for(venue: str, rest_base_url: str | None) -> str | None:
    """URL stream bawaan pada jaringan yang sama dengan sumber REST, atau None bila tak dikenal."""
    if rest_base_url is None:
        return None
    return _STREAM_FOR_REST.get(venue, {}).get(rest_base_url.rstrip("/"))


def stream_codec(
    venue: str, symbols: Iterable[str], *, rest_base_url: str | None, url: str | None
) -> StreamCodec | None:
    """Codec stream untuk venue sumber data, atau None (tetap REST).

    `url` (override operator) dipakai apa adanya; tanpa override, stream harus satu jaringan
    dengan REST (M2): testnet REST -> testnet stream, REST tak dikenal -> tanpa stream.
    """
    wanted = tuple(dict.fromkeys(symbols))
    chosen = url or stream_url_for(venue, rest_base_url)
    if not wanted or chosen is None:
        return None
    if venue == "binance":
        return BinanceBookTickerCodec(wanted, chosen)
    if venue == "hyperliquid":
        return HyperliquidBboCodec(wanted, chosen)
    return None
