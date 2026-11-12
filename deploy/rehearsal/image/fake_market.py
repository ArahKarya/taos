#!/usr/bin/python3
"""Pasar palsu offline untuk gladi bersih: REST publik Binance + `/info` Hyperliquid.

/etc/hosts di container mengarahkan data-api.binance.vision dan api.hyperliquid.xyz ke
127.0.0.1; server ini mendengar di 127.0.0.1:443 dengan sertifikat dari CA gladi (dipercaya lewat
bundle certifi venv /opt/taos dan store sistem). Jadi config profil memakai URL bawaan, persis
seperti di Pi, tetapi tidak ada satu paket pun keluar dari container (--network none).

Harga deterministik dari waktu (gelombang + derau hash), sehingga candle historis untuk backtest
selalu tersedia dan konsisten antar-permintaan. Semua angka dikirim sebagai string desimal.
"""

import hashlib
import json
import math
import ssl
import sys
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

CERT = "/etc/taos-rehearsal/market/server.pem"
KEY = "/etc/taos-rehearsal/market/server.key"
BASES = {"BTC": 60000.0, "ETH": 3000.0, "SOL": 150.0}
QUOTES = ("USDT", "USDC")
STEP_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
}


def _noise(coin: str, slot: int) -> float:
    digest = hashlib.sha256(f"{coin}:{slot}".encode()).digest()
    return int.from_bytes(digest[:4], "big") / 2**32 - 0.5


def price(coin: str, ms: int) -> float:
    base = BASES.get(coin, 100.0)
    t = ms / 1000.0
    wave = 0.08 * math.sin(2 * math.pi * t / (9 * 86400)) + 0.02 * math.sin(
        2 * math.pi * t / (19 * 3600)
    )
    return base * (1 + wave + 0.002 * _noise(coin, int(t // 60)))


def _fmt(value: float, places: int = 2) -> str:
    return str(Decimal(f"{value:.{places}f}"))


def candle(coin: str, open_ms: int, step: int) -> tuple[str, str, str, str, str]:
    samples = [price(coin, open_ms + step * i // 8) for i in range(9)]
    vol = 10 + 5 * (_noise(coin, open_ms // step) + 0.5)
    return (
        _fmt(samples[0]),
        _fmt(max(samples)),
        _fmt(min(samples)),
        _fmt(samples[-1]),
        _fmt(vol, 4),
    )


def candle_opens(step: int, start: int | None, end: int, limit: int) -> list[int]:
    last_open = end - end % step
    first = last_open - step * (limit - 1) if start is None else start + -start % step
    opens: list[int] = []
    t = first
    while t <= last_open and len(opens) < limit:
        opens.append(t)
        t += step
    return opens


def _now_ms() -> int:
    return int(time.time() * 1000)


def _split(symbol: str) -> tuple[str, str]:
    for quote in QUOTES:
        if symbol.endswith(quote):
            return symbol[: -len(quote)], quote
    return symbol, "USDT"


def binance(path: str, query: dict[str, str]) -> object:
    coin, quote = _split(query.get("symbol", "BTCUSDT"))
    now = _now_ms()
    mid = price(coin, now)
    if path == "/api/v3/ticker/bookTicker":
        return {
            "symbol": coin + quote,
            "bidPrice": _fmt(mid * 0.9999),
            "bidQty": "1.5",
            "askPrice": _fmt(mid * 1.0001),
            "askQty": "1.5",
        }
    if path == "/api/v3/depth":
        depth = min(int(query.get("limit", "20")), 100)
        return {
            "lastUpdateId": now,
            "bids": [[_fmt(mid * (1 - 0.0001 * (i + 1))), "2.0"] for i in range(depth)],
            "asks": [[_fmt(mid * (1 + 0.0001 * (i + 1))), "2.0"] for i in range(depth)],
        }
    if path == "/api/v3/klines":
        step = STEP_MS[query.get("interval", "1h")]
        start = int(query["startTime"]) if "startTime" in query else None
        end = min(int(query.get("endTime", now)), now)
        rows: list[list[object]] = []
        for t in candle_opens(step, start, end, min(int(query.get("limit", "500")), 1000)):
            o, h, low, c, v = candle(coin, t, step)
            rows.append([t, o, h, low, c, v, t + step - 1, "0", 100, "0", "0", "0"])
        return rows
    if path == "/api/v3/exchangeInfo":
        return {
            "symbols": [
                {
                    "symbol": coin + quote,
                    "status": "TRADING",
                    "baseAsset": coin,
                    "quoteAsset": quote,
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                        {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001"},
                        {"filterType": "NOTIONAL", "minNotional": "5"},
                    ],
                }
            ]
        }
    if path in {"/api/v3/ping", "/api/v3/time"}:
        return {"serverTime": now} if path.endswith("time") else {}
    return None


def hyperliquid(body: dict[str, object]) -> object:
    kind = body.get("type")
    now = _now_ms()
    if kind == "l2Book":
        coin = str(body.get("coin", "BTC"))
        mid = price(coin, now)
        levels = [
            [
                {"px": _fmt(mid * (1 - s * 0.0001 * (i + 1)), 1), "sz": "3.0", "n": 2}
                for i in range(20)
            ]
            for s in (1, -1)
        ]
        return {"coin": coin, "time": now, "levels": levels}
    if kind == "candleSnapshot":
        req = body.get("req")
        req = req if isinstance(req, dict) else {}
        coin, step = str(req.get("coin", "BTC")), STEP_MS[str(req.get("interval", "1h"))]
        start, end = int(req.get("startTime", now)), min(int(req.get("endTime", now)), now)
        rows: list[dict[str, object]] = []
        for t in candle_opens(step, start, end, 5000):
            o, h, low, c, v = candle(coin, t, step)
            rows.append(
                {
                    "t": t,
                    "T": t + step - 1,
                    "s": coin,
                    "i": req.get("interval"),
                    "o": o,
                    "c": c,
                    "h": h,
                    "l": low,
                    "v": v,
                    "n": 100,
                }
            )
        return rows
    if kind == "metaAndAssetCtxs":
        universe = [
            {"name": c, "szDecimals": 5 if c == "BTC" else 4, "maxLeverage": 40} for c in BASES
        ]
        ctxs = [
            {
                "funding": "0.0000125",
                "markPx": _fmt(price(c, now), 1),
                "midPx": _fmt(price(c, now), 1),
                "oraclePx": _fmt(price(c, now), 1),
                "openInterest": "1000.0",
                "dayNtlVlm": "1000000.0",
                "premium": "0.0",
            }
            for c in BASES
        ]
        return [{"universe": universe}, ctxs]
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            self._answer(binance(url.path, query))
        except (KeyError, ValueError) as exc:
            self._send(400, {"code": -1100, "msg": f"bad request: {exc}"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            self._answer(hyperliquid(body) if self.path == "/info" else None)
        except (KeyError, ValueError, TypeError) as exc:
            self._send(400, {"error": str(exc)})

    def _answer(self, payload: object) -> None:
        if payload is None:
            self._send(404, {"code": -1, "msg": f"rehearsal: no fake for {self.path}"})
        else:
            self._send(200, payload)

    def _send(self, status: int, payload: object) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        # Hanya permintaan yang tidak dipalsukan (4xx): petunjuk endpoint yang perlu ditambah.
        if len(args) > 1 and str(args[1]).startswith("4"):
            print(f"{self.command} {self.path} -> {args[1]}", flush=True)


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 443), Handler)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CERT, KEY)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    print("fake market listening on 127.0.0.1:443", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
