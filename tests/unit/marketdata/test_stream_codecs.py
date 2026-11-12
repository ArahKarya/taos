"""Codec stream publik Binance (bookTicker + 24hrTicker) dan Hyperliquid (bbo), B51.

Payload contoh berbentuk sama dengan yang diamati read-only dari stream publik nyata (11 Nov 2026).
"""

import ast
import inspect
import json
import textwrap
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.marketdata.stream_codecs import (
    BINANCE_STREAM_URL,
    BINANCE_TESTNET_STREAM_URL,
    HL_STREAM_URL,
    HL_TESTNET_STREAM_URL,
    MAX_FUTURE_SKEW,
    BinanceBookTickerCodec,
    HyperliquidBboCodec,
    exchange_time,
    load_message,
    stream_codec,
)

D = Decimal
NOW = datetime(2026, 11, 11, 12, tzinfo=UTC)
E_MS = int(NOW.timestamp() * 1000)


def b_ticker(symbol: str = "BTCUSDT", bid: object = "73768.00000000", ask: object = "73768.01",
             event_ms: object = E_MS) -> str:  # fmt: skip
    data = {"e": "24hrTicker", "E": event_ms, "s": symbol, "b": bid, "a": ask, "c": "73768.01"}
    return json.dumps({"stream": f"{symbol.lower()}@ticker", "data": data})


def b_book(symbol: str = "BTCUSDT", bid: object = "73768.10", ask: object = "73768.20") -> str:
    data = {"u": 1, "s": symbol, "b": bid, "B": "0.1", "a": ask, "A": "0.2"}
    return json.dumps({"stream": f"{symbol.lower()}@bookTicker", "data": data})


def hl_bbo(coin: str = "BTC", bid: object = "73678.0", ask: object = "73683.0",
           time_ms: object = E_MS) -> str:  # fmt: skip
    def level(px: object) -> object:
        return None if px is None else {"px": px, "sz": "0.1", "n": 1}

    data = {"coin": coin, "time": time_ms, "bbo": [level(bid), level(ask)]}
    return json.dumps({"channel": "bbo", "data": data})


# --- Binance ---------------------------------------------------------------------------------


def test_binance_url_lists_book_and_ticker_streams_per_symbol() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT", "ETH/USDT"], BINANCE_STREAM_URL + "/")
    assert codec.url == (
        "wss://data-stream.binance.vision/stream?streams="
        "btcusdt@bookTicker/btcusdt@ticker/ethusdt@bookTicker/ethusdt@ticker"
    )
    assert codec.subscriptions() == ()
    assert codec.keepalive is None


def test_binance_ticker_sets_exchange_time() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    [quote] = codec.parse(b_ticker(), NOW + timedelta(seconds=1))
    assert quote.symbol == "BTC/USDT"
    assert quote.venue == "binance"
    assert quote.bid == D("73768.00000000")
    assert quote.ask == D("73768.01")
    assert quote.source_ts == NOW  # E, bukan waktu terima
    assert quote.received_ts == NOW + timedelta(seconds=1)


def test_binance_book_ticker_without_exchange_time_is_dropped() -> None:
    # bookTicker spot tidak membawa timestamp: tanpa jangkar 24hrTicker tidak ada harga.
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    assert codec.parse(b_book(), NOW) == []


def test_binance_book_ticker_uses_last_exchange_time_not_arrival() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    codec.parse(b_ticker(), NOW)
    # Tiba 30 detik kemudian (mis. buffer setelah macet): tetap berumur sejak E terakhir.
    [quote] = codec.parse(b_book(), NOW + timedelta(seconds=30))
    assert quote.bid == D("73768.10")
    assert quote.source_ts == NOW
    assert quote.mid == (D("73768.10") + D("73768.20")) / 2


def test_binance_reset_forgets_exchange_time() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    codec.parse(b_ticker(), NOW)
    codec.reset()
    assert codec.parse(b_book(), NOW) == []


def test_binance_out_of_order_ticker_is_ignored() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    codec.parse(b_ticker(event_ms=E_MS + 2000), NOW)
    assert codec.parse(b_ticker(event_ms=E_MS), NOW) == []


def test_binance_unknown_symbol_is_ignored() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    assert codec.parse(b_ticker("DOGEUSDT"), NOW) == []


def test_decimal_exactness() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    [quote] = codec.parse(b_ticker(bid="0.10000000000000000001", ask="0.30000000000000000004"),
                          NOW)  # fmt: skip
    assert quote.bid == D("0.10000000000000000001")
    assert quote.ask == D("0.30000000000000000004")
    assert isinstance(quote.mid, Decimal)


@pytest.mark.parametrize(
    "raw",
    [
        b_ticker(bid=73768.0),  # angka JSON, bukan string: ditolak (float-looking)
        b_ticker(bid=73768),
        b_ticker(bid="NaN"),
        b_ticker(bid="Infinity"),
        b_ticker(bid="-1"),
        b_ticker(bid="0"),
        b_ticker(bid="abc"),
        b_ticker(bid=None),
        b_ticker(bid="2", ask="1"),  # bid > ask
        b_ticker(event_ms="1794410045014"),
        b_ticker(event_ms=True),
        b_ticker(event_ms=1.5),
        '{"stream": "btcusdt@ticker", "data": {"E": NaN, "s": "BTCUSDT", "b": "1", "a": "2"}}',
        '{"stream": "btcusdt@ticker"}',
        '{"stream": 5, "data": {}}',
        "[]",
        "not json",
        "",
    ],
)
def test_binance_malformed_payload_raises_value_error(raw: str) -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    with pytest.raises(ValueError):  # noqa: PT011 - semua cacat dilaporkan sebagai ValueError
        codec.parse(raw, NOW)


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_json_literals_are_rejected_at_load(literal: str) -> None:
    with pytest.raises(ValueError, match="non-finite"):
        load_message(f'{{"x": {literal}}}')


def test_json_numbers_never_become_float() -> None:
    body = load_message('{"x": 0.1, "y": 7}')
    assert body == {"x": Decimal("0.1"), "y": 7}
    assert isinstance(body["x"], Decimal)


def test_binary_frame_is_rejected() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    with pytest.raises(ValueError, match="binary"):
        codec.parse(b_ticker().encode(), NOW)


# --- Hyperliquid -----------------------------------------------------------------------------


def test_hyperliquid_subscribes_bbo_per_coin_and_pings() -> None:
    codec = HyperliquidBboCodec(["BTC/USDC:USDC", "ETH/USDC:USDC"], HL_STREAM_URL)
    assert codec.url == HL_STREAM_URL
    assert [json.loads(s) for s in codec.subscriptions()] == [
        {"method": "subscribe", "subscription": {"type": "bbo", "coin": "BTC"}},
        {"method": "subscribe", "subscription": {"type": "bbo", "coin": "ETH"}},
    ]
    assert codec.keepalive is not None
    assert json.loads(codec.keepalive) == {"method": "ping"}


def test_hyperliquid_bbo_quote() -> None:
    codec = HyperliquidBboCodec(["BTC/USDC:USDC"], HL_STREAM_URL)
    [quote] = codec.parse(hl_bbo(), NOW + timedelta(seconds=1))
    assert quote.symbol == "BTC/USDC:USDC"
    assert quote.venue == "hyperliquid"
    assert (quote.bid, quote.ask) == (D("73678.0"), D("73683.0"))
    assert quote.source_ts == NOW


@pytest.mark.parametrize(
    "raw",
    [
        '{"channel": "subscriptionResponse", "data": {"method": "subscribe"}}',
        '{"channel": "pong"}',
        hl_bbo(bid=None),  # buku satu sisi: tidak ada quote (fail-closed)
        hl_bbo(coin="SOL"),
    ],
)
def test_hyperliquid_non_quote_messages_yield_nothing(raw: str) -> None:
    assert HyperliquidBboCodec(["BTC/USDC:USDC"], HL_STREAM_URL).parse(raw, NOW) == []


def test_hyperliquid_out_of_order_and_reset() -> None:
    codec = HyperliquidBboCodec(["BTC/USDC:USDC"], HL_STREAM_URL)
    codec.parse(hl_bbo(time_ms=E_MS + 1000), NOW)
    assert codec.parse(hl_bbo(time_ms=E_MS), NOW) == []
    codec.reset()
    assert len(codec.parse(hl_bbo(time_ms=E_MS), NOW)) == 1


@pytest.mark.parametrize(
    "raw",
    [
        hl_bbo(bid=73678.0),
        hl_bbo(bid="nan"),
        hl_bbo(time_ms=None),
        hl_bbo(bid="5", ask="4"),
        '{"channel": "error", "data": "Invalid subscription"}',
        '{"channel": "bbo", "data": {"coin": "BTC", "time": 1, "bbo": []}}',
        '{"channel": "bbo"}',
        '{"channel": "bbo", "data": {"coin": "BTC", "time": 1, "bbo": [1, 2]}}',
    ],
)
def test_hyperliquid_malformed_payload_raises_value_error(raw: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - semua cacat dilaporkan sebagai ValueError
        HyperliquidBboCodec(["BTC/USDC:USDC"], HL_STREAM_URL).parse(raw, NOW)


# --- pemilihan codec -------------------------------------------------------------------------


SYMBOLS = {"binance": ["BTC/USDT"], "hyperliquid": ["BTC/USDC:USDC"]}
BINANCE_REST = "https://data-api.binance.vision"


def _stream_url(venue: str, rest: str | None, override: str | None = None) -> str | None:
    codec = stream_codec(venue, SYMBOLS[venue], rest_base_url=rest, url=override)
    return None if codec is None else codec.url


def test_stream_codec_follows_the_rest_source_network() -> None:
    # M2: jaringan stream diturunkan dari base URL REST yang sama, bukan dari flag terpisah.
    assert _stream_url("binance", BINANCE_REST) == (
        BINANCE_STREAM_URL + "/stream?streams=btcusdt@bookTicker/btcusdt@ticker"
    )
    assert _stream_url("binance", "https://api.binance.com/") is not None
    testnet = _stream_url("binance", "https://testnet.binance.vision")
    assert testnet is not None
    assert testnet.startswith(BINANCE_TESTNET_STREAM_URL + "/stream?")
    assert _stream_url("hyperliquid", "https://api.hyperliquid.xyz") == HL_STREAM_URL
    testnet_hl = _stream_url("hyperliquid", "https://api.hyperliquid-testnet.xyz")
    assert testnet_hl == HL_TESTNET_STREAM_URL
    # REST mirror/tak dikenal: jaringannya tak bisa dipastikan -> tanpa stream (tetap REST) ...
    assert _stream_url("binance", "https://mirror.example") is None
    assert _stream_url("binance", None) is None
    # ... kecuali operator menyebut URL stream secara eksplisit.
    explicit = _stream_url("hyperliquid", "https://mirror.example", "wss://x.test/ws")
    assert explicit == "wss://x.test/ws"
    bybit = stream_codec("bybit", ["BTC/USDT"], rest_base_url="https://api.bybit.com", url=None)
    assert bybit is None
    assert stream_codec("binance", [], rest_base_url=BINANCE_REST, url=None) is None


# --- H1: timestamp dari masa depan -----------------------------------------------------------


def test_binance_far_future_event_is_rejected_and_does_not_pin_the_clock() -> None:
    codec = BinanceBookTickerCodec(["BTC/USDT"], BINANCE_STREAM_URL)
    with pytest.raises(ValueError, match="future"):
        codec.parse(b_ticker(event_ms=E_MS + 3_600_000), NOW)
    assert codec.parse(b_book(), NOW) == []  # jangkar tidak ikut terisi
    [quote] = codec.parse(b_ticker(), NOW)  # event yang benar diterima lagi
    assert quote.source_ts == NOW


def test_hyperliquid_far_future_time_is_rejected_and_does_not_pin_the_clock() -> None:
    codec = HyperliquidBboCodec(["BTC/USDC:USDC"], HL_STREAM_URL)
    with pytest.raises(ValueError, match="future"):
        codec.parse(hl_bbo(time_ms=E_MS + 3_600_000), NOW)
    [quote] = codec.parse(hl_bbo(), NOW)
    assert quote.source_ts == NOW


def test_small_clock_skew_within_tolerance_is_accepted() -> None:
    codec = HyperliquidBboCodec(["BTC/USDC:USDC"], HL_STREAM_URL)
    ahead = int(MAX_FUTURE_SKEW.total_seconds() * 1000)
    assert len(codec.parse(hl_bbo(time_ms=E_MS + ahead), NOW)) == 1
    with pytest.raises(ValueError, match="future"):
        codec.parse(hl_bbo(time_ms=E_MS + ahead + 1), NOW)


# --- M3/M4: angka waktu ekstrem dan JSON bersarang dalam -------------------------------------


@pytest.mark.parametrize("value", [1, 10**20, 2**63, -(10**20), 0])
def test_exchange_time_out_of_range_is_malformed(value: int) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - semua cacat dilaporkan sebagai ValueError
        exchange_time(value, "E", NOW)


def test_exchange_time_is_exact_without_float() -> None:
    assert exchange_time(E_MS + 1, "E", NOW) == NOW + timedelta(milliseconds=1)
    odd = 1_794_410_045_013
    later = datetime(2027, 1, 1, tzinfo=UTC)
    assert exchange_time(odd, "E", later).microsecond == 13_000


def test_exchange_time_uses_no_float_division() -> None:
    # M3: CPython membulatkan fromtimestamp ke mikrodetik, jadi pembagian float tidak terlihat
    # salah pada rentang ms yang diizinkan; aturan #3 (tanpa float) diperiksa secara struktur.
    tree = ast.parse(textwrap.dedent(inspect.getsource(exchange_time)))
    divisions = [n for n in ast.walk(tree) if isinstance(n, ast.BinOp)
                 and isinstance(n.op, ast.Div)]  # fmt: skip
    calls = [n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]  # fmt: skip
    assert divisions == []
    assert "fromtimestamp" not in calls


def test_deeply_nested_json_is_malformed_not_recursion_error() -> None:
    raw = '{"a": ' + "[" * 20_000 + "]" * 20_000 + "}"
    assert len(raw) < 64 * 1024
    with pytest.raises(ValueError, match="nested"):
        load_message(raw)


def test_depth_limit_ignores_brackets_inside_strings() -> None:
    body = load_message('{"a": "' + "[" * 100 + '\\"{{", "b": [[1]]}')
    assert body["b"] == [[1]]
    with pytest.raises(ValueError, match="nested"):
        load_message("{" + '"a": [' * 40 + "]" * 40 + "}")


# --- L5: dua simbol ke kunci stream yang sama ------------------------------------------------


def test_duplicate_stream_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="same stream"):
        BinanceBookTickerCodec(["BTC/USDT", "btc/usdt"], BINANCE_STREAM_URL)
    with pytest.raises(ValueError, match="same stream"):
        HyperliquidBboCodec(["BTC/USDC:USDC", "BTC/USDC"], HL_STREAM_URL)
