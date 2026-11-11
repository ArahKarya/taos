"""Codec stream publik Binance (bookTicker + 24hrTicker) dan Hyperliquid (bbo), B51.

Payload contoh berbentuk sama dengan yang diamati read-only dari stream publik nyata (11 Nov 2026).
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.marketdata.stream_codecs import (
    BINANCE_STREAM_URL,
    BINANCE_TESTNET_STREAM_URL,
    HL_STREAM_URL,
    HL_TESTNET_STREAM_URL,
    BinanceBookTickerCodec,
    HyperliquidBboCodec,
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
    with pytest.raises(ValueError):  # noqa: PT011
        HyperliquidBboCodec(["BTC/USDC:USDC"], HL_STREAM_URL).parse(raw, NOW)


# --- pemilihan codec -------------------------------------------------------------------------


def test_stream_codec_selection() -> None:
    binance = stream_codec("binance", ["BTC/USDT"], testnet=False, url=None)
    assert isinstance(binance, BinanceBookTickerCodec)
    assert binance.url.startswith(BINANCE_STREAM_URL + "/stream?")
    testnet = stream_codec("binance", ["BTC/USDT"], testnet=True, url=None)
    assert testnet is not None
    assert testnet.url.startswith(BINANCE_TESTNET_STREAM_URL + "/stream?")
    hl = stream_codec("hyperliquid", ["BTC/USDC:USDC"], testnet=True, url=None)
    assert hl is not None
    assert hl.url == HL_TESTNET_STREAM_URL
    custom = stream_codec("hyperliquid", ["BTC/USDC:USDC"], testnet=False, url="wss://x.test/ws")
    assert custom is not None
    assert custom.url == "wss://x.test/ws"
    assert stream_codec("bybit", ["BTC/USDT"], testnet=False, url=None) is None
    assert stream_codec("dex", ["SOL/USDC"], testnet=False, url=None) is None
    assert stream_codec("binance", [], testnet=False, url=None) is None
