"""Tabel CEX spot: exchange -> sumber data publik, stop native, dan adapter live (B50).

Satu baris per bursa supaya bursa baru (mis. Indodax, Tokocrypto) cukup menambah entri, tanpa
menyentuh perakitan runtime, backtest, shadow, atau doctor yang membaca tabel ini.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from taos.marketdata.binance_public import DEFAULT_BASE_URL as BINANCE_URL
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.bybit_public import DEFAULT_BASE_URL as BYBIT_URL
from taos.marketdata.bybit_public import BybitPublicSource
from taos.marketdata.okx_public import DEFAULT_BASE_URL as OKX_URL
from taos.marketdata.okx_public import OkxPublicSource
from taos.marketdata.source import MarketDataSource

SourceFactory = Callable[[str | None, Callable[[], datetime]], MarketDataSource]


@dataclass(frozen=True)
class SpotExchange:
    source: SourceFactory  # (base_url atau None = bawaan, clock) -> sumber publik
    native_stop: bool  # bursa punya stop native spot: paper meniru, guardian jadi cadangan
    live_adapter: bool  # adapter order live tersedia (live_micro/shadow ber-akun)


def _binance(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return BinancePublicSource(base_url=url or BINANCE_URL, clock=clock)


def _bybit(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return BybitPublicSource(base_url=url or BYBIT_URL, clock=clock)


def _okx(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return OkxPublicSource(base_url=url or OKX_URL, clock=clock)


# Bybit (order kondisional/TP-SL spot) dan OKX (algo order trigger/conditional spot) punya stop
# native di spot; adapter live keduanya ditunda sampai operator punya akun dan kunci (B50).
SPOT_EXCHANGES: Mapping[str, SpotExchange] = MappingProxyType(
    {
        "binance": SpotExchange(_binance, native_stop=True, live_adapter=True),
        "bybit": SpotExchange(_bybit, native_stop=True, live_adapter=False),
        "okx": SpotExchange(_okx, native_stop=True, live_adapter=False),
    }
)

DEFAULT_EXCHANGE = "binance"


def spot_exchange(exchange: str | None) -> SpotExchange | None:
    """Entri bursa spot; None/"paper" berarti data Binance seperti sebelum B50."""
    if exchange in {None, "paper"}:
        return SPOT_EXCHANGES[DEFAULT_EXCHANGE]
    return SPOT_EXCHANGES.get(str(exchange))


def public_only_exchanges() -> frozenset[str]:
    """Bursa yang baru punya data publik (paper/shadow tanpa akun), belum adapter live."""
    return frozenset(name for name, entry in SPOT_EXCHANGES.items() if not entry.live_adapter)


LIVE_ADAPTER_MISSING = "adapter live belum ada; butuh akun & kunci API (B50)"
