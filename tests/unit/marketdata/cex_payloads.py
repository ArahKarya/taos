"""Payload REST publik Bybit v5 dan OKX v5 berbentuk respons asli, untuk MockTransport.

Bentuk diambil dari contoh respons dokumentasi resmi (Bybit v5 market/tickers, orderbook, kline,
instruments-info; OKX v5 market/ticker, books, candles, history-candles, public/instruments).
Panggilan live dari mesin pengembang (Indonesia) diblokir DNS (api.bybit.com dan www.okx.com
resolve ke ::1, B19), jadi belum direkam dari jaringan; cocokkan ulang dengan
`taos doctor --live` di Pi.
"""

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import httpx

Handler = Callable[[httpx.Request], httpx.Response]

BYBIT_TIME = 1794384000123  # 2026-11-11 08:00:00.123 UTC

BYBIT_TICKER: dict[str, Any] = {
    "retCode": 0,
    "retMsg": "OK",
    "result": {
        "category": "spot",
        "list": [
            {
                "symbol": "BTCUSDT",
                "bid1Price": "20517.96",
                "bid1Size": "2",
                "ask1Price": "20527.77",
                "ask1Size": "1.862172",
                "lastPrice": "20533.13",
                "prevPrice24h": "20393.48",
                "price24hPcnt": "0.0068",
                "highPrice24h": "21128.12",
                "lowPrice24h": "20318.89",
                "turnover24h": "243765620.65899866",
                "volume24h": "11801.27771",
                "usdIndexPrice": "20784.12009279",
            }
        ],
    },
    "retExtInfo": {},
    "time": BYBIT_TIME,
}

BYBIT_BOOK: dict[str, Any] = {
    "retCode": 0,
    "retMsg": "OK",
    "result": {
        "s": "BTCUSDT",
        "a": [["65557.7", "16.606555"], ["65558.1", "0.5"]],
        "b": [["65485.47", "47.081829"], ["65485.4", "1"]],
        "ts": 1716863719031,
        "u": 230704,
        "seq": 1432604333,
        "cts": 1716863718905,
    },
    "retExtInfo": {},
    "time": 1716863719382,
}

BYBIT_INSTRUMENT: dict[str, Any] = {
    "retCode": 0,
    "retMsg": "OK",
    "result": {
        "category": "spot",
        "list": [
            {
                "symbolId": 9,
                "symbol": "BTCUSDT",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "innovation": "0",
                "status": "Trading",
                "marginTrading": "utaOnly",
                "stTag": "0",
                "lotSizeFilter": {
                    "basePrecision": "0.000001",
                    "quotePrecision": "0.0000001",
                    "minOrderQty": "0.000011",
                    "maxOrderQty": "83",
                    "minOrderAmt": "5",
                    "maxOrderAmt": "8000000",
                    "maxLimitOrderQty": "83",
                    "maxMarketOrderQty": "41.5",
                    "postOnlyMaxLimitOrderSize": "60000",
                },
                "priceFilter": {"tickSize": "0.1"},
                "riskParameters": {"priceLimitRatioX": "0.005", "priceLimitRatioY": "0.01"},
                "symbolType": "",
            }
        ],
    },
    "retExtInfo": {},
    "time": 1760027412300,
}


def bybit_kline(rows: list[list[str]]) -> dict[str, Any]:
    return {
        "retCode": 0,
        "retMsg": "OK",
        "result": {"symbol": "BTCUSDT", "category": "spot", "list": rows},
        "retExtInfo": {},
        "time": BYBIT_TIME,
    }


def bybit_error(code: int, message: str) -> dict[str, Any]:
    return {"retCode": code, "retMsg": message, "result": {}, "retExtInfo": {}, "time": BYBIT_TIME}


OKX_TICKER: dict[str, Any] = {
    "code": "0",
    "msg": "",
    "data": [
        {
            "instType": "SPOT",
            "instId": "BTC-USDT",
            "last": "9999.99",
            "lastSz": "0.1",
            "askPx": "9999.99",
            "askSz": "11",
            "bidPx": "8888.88",
            "bidSz": "5",
            "open24h": "9000",
            "high24h": "10000",
            "low24h": "8888.88",
            "volCcy24h": "2222",
            "vol24h": "2222",
            "sodUtc0": "0.1",
            "sodUtc8": "0.1",
            "ts": "1597026383085",
        }
    ],
}

OKX_BOOK: dict[str, Any] = {
    "code": "0",
    "msg": "",
    "data": [
        {
            "asks": [["41006.8", "0.60038921", "0", "1"], ["41006.9", "1", "0", "2"]],
            "bids": [["41006.3", "0.30178218", "0", "2"], ["41006.2", "3", "0", "1"]],
            "ts": "1629966436396",
        }
    ],
}

OKX_INSTRUMENT: dict[str, Any] = {
    "code": "0",
    "msg": "",
    "data": [
        {
            "instType": "SPOT",
            "instId": "BTC-USDT",
            "uly": "",
            "instFamily": "",
            "baseCcy": "BTC",
            "quoteCcy": "USDT",
            "settleCcy": "",
            "ctVal": "",
            "ctMult": "",
            "ctValCcy": "",
            "listTime": "1606468572000",
            "lever": "10",
            "tickSz": "0.1",
            "lotSz": "0.00000001",
            "minSz": "0.00001",
            "ctType": "",
            "state": "live",
            "maxLmtSz": "9999999999",
            "maxMktSz": "1000000",
        }
    ],
}


def okx_rows(rows: list[list[str]]) -> dict[str, Any]:
    return {"code": "0", "msg": "", "data": rows}


def okx_error(code: str, message: str) -> dict[str, Any]:
    return {"code": code, "msg": message, "data": []}


def okx_row(ts_ms: int, close: str, *, confirm: str = "1") -> list[str]:
    """[ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm] seperti respons OKX."""
    return [str(ts_ms), close, close, close, close, "8.5", "850", "850", confirm]


def copy(payload: dict[str, Any]) -> dict[str, Any]:
    return deepcopy(payload)
