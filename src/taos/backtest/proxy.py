"""`--price-proxy binance-spot`: backtest perps dengan harga Binance spot dari Data Hub lokal.

Hyperliquid hanya menyimpan ~5000 candle per interval, jadi backtest perps multi-tahun tidak punya
harga maupun ATR 1h (R12/R19 menolak semua order). Opsi ini (hanya backtest, harus diminta) memuat
SEMUA seri yang dibutuhkan mesin (timeframe strategi dan ATR) untuk `BASE/QUOTE:SETTLE` dari
`BASE/USDT` di hub. Tidak ada jalur cadangan: seri yang tidak tertutup hub penuh menggagalkan run,
jadi satu run tidak pernah mencampur sumber. Funding dan basis perps tidak disimulasikan; laporan
dan JSON menyatakannya. Aturan pasar (tick/lot) tetap dari venue perps.
"""

import re
from dataclasses import replace
from datetime import datetime
from typing import Protocol

from taos.backtest.engine import BacktestError
from taos.datahub.names import SOURCE_BINANCE
from taos.domain.types import Candle

PROXY_BINANCE_SPOT = "binance-spot"
PROXY_QUOTE = "USDT"
# Huruf besar/angka saja: basis berskala (kPEPE = 1000 PEPE) akan salah harga 1000x di spot.
_BASE = re.compile(r"[A-Z0-9]{1,20}")
_NOTE = (
    "PRICE PROXY: perp prices are Binance spot history ({pairs}) from the local Data Hub;"
    " perp basis and funding are NOT simulated (backtest funding is always 0);"
    " market rules come from the perp venue"
)


class ProxyHub(Protocol):
    def slice(
        self, venue: str, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...] | None: ...

    def note(self) -> str | None: ...


def parse_price_proxy(value: str | None) -> str | None:
    if value is None:
        return None
    if value != PROXY_BINANCE_SPOT:
        raise ValueError(f"--price-proxy must be '{PROXY_BINANCE_SPOT}'")
    return value


def proxy_symbol(perp: str) -> str:
    """`BASE/QUOTE:SETTLE` -> `BASE/USDT`; simbol lain ditolak."""
    pair, colon, settle = perp.partition(":")
    base, slash, quote = pair.partition("/")
    if not (colon and slash and settle and quote and _BASE.fullmatch(base)):
        raise BacktestError(
            f"price proxy {PROXY_BINANCE_SPOT}: {perp!r} is not a perp symbol BASE/QUOTE:SETTLE"
            " with an uppercase base (rescaled bases like kPEPE have no spot equivalent)"
        )
    return f"{base}/{PROXY_QUOTE}"


class SpotProxy:
    """Pemuat seri backtest: candle spot hub dilabeli ulang dengan simbol perps."""

    def __init__(self, hub: ProxyHub) -> None:
        self._hub = hub
        self._series: list[tuple[str, str, str]] = []

    def load(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...]:
        spot = proxy_symbol(symbol)
        rows = self._hub.slice(SOURCE_BINANCE, spot, timeframe, start, end)
        if rows is None:
            raise BacktestError(
                f"--price-proxy {PROXY_BINANCE_SPOT}: Data Hub does not cover {spot} {timeframe}"
                f" from {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} UTC (missing, stale or"
                f" unreadable; no fallback to the exchange); run: taos data backfill"
                f" --symbol {spot} --timeframe {timeframe} --since {start:%Y-%m-%d}"
            )
        if (symbol, spot, timeframe) not in self._series:
            self._series.append((symbol, spot, timeframe))
        return tuple(replace(c, symbol=symbol) for c in rows)

    def note(self) -> str:
        pairs = ", ".join(f"{perp} <- {spot} {tf}" for perp, spot, tf in self._series)
        return _NOTE.format(pairs=pairs or "none loaded")

    def source_note(self) -> str | None:
        return self._hub.note()

    def to_dict(self) -> dict[str, object]:
        return {
            "source": PROXY_BINANCE_SPOT,
            "series": [
                {"symbol": perp, "proxy": spot, "timeframe": tf} for perp, spot, tf in self._series
            ],
            "funding_simulated": False,
            "basis_simulated": False,
            "note": self.note(),
        }


def with_banner(lines: list[str], proxy: SpotProxy | None) -> list[str]:
    """Baris peringatan tepat di bawah judul laporan, supaya tidak terbaca sebagai harga perps."""
    if proxy is None:
        return lines
    return [*lines[:1], proxy.note(), *lines[1:]]


def with_proxy(payload: dict[str, object], proxy: SpotProxy | None) -> dict[str, object]:
    return payload if proxy is None else {**payload, "price_proxy": proxy.to_dict()}
