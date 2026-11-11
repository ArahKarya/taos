"""Tabel CEX spot: exchange -> sumber data publik, stop native, adapter live, unit (B50).

Satu baris per bursa supaya bursa baru cukup menambah entri, tanpa menyentuh perakitan runtime,
backtest, shadow, doctor, atau validasi config yang membaca tabel ini.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType

from taos.marketdata.binance_public import DEFAULT_BASE_URL as BINANCE_URL
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.bybit_public import DEFAULT_BASE_URL as BYBIT_URL
from taos.marketdata.bybit_public import BybitPublicSource
from taos.marketdata.indodax_public import DEFAULT_BASE_URL as INDODAX_URL
from taos.marketdata.indodax_public import RATE_LIMIT_PER_MIN as INDODAX_RATE_LIMIT
from taos.marketdata.indodax_public import IndodaxPublicSource
from taos.marketdata.okx_public import DEFAULT_BASE_URL as OKX_URL
from taos.marketdata.okx_public import OkxPublicSource
from taos.marketdata.source import MarketDataSource
from taos.marketdata.tokocrypto_public import DEFAULT_BASE_URL as TOKOCRYPTO_URL
from taos.marketdata.tokocrypto_public import TokocryptoPublicSource

SourceFactory = Callable[[str | None, Callable[[], datetime]], MarketDataSource]
PAPER_FEE_BPS = Decimal(10)  # fee taker spot standar bila bursa tidak menyebut lain


@dataclass(frozen=True)
class SpotExchange:
    source: SourceFactory  # (base_url atau None = bawaan, clock) -> sumber publik
    native_stop: bool  # bursa punya stop native spot: paper meniru, guardian jadi cadangan
    live_adapter: bool  # adapter order live tersedia (live_micro/shadow ber-akun)
    label: str = ""  # nama tampilan di pesan validasi/doctor
    default_base_url: str = ""  # untuk petunjuk jalur jaringan di doctor
    # Mata uang quote wajib (profil IDR untuk bursa rupiah); None = bebas (USDT dll.).
    quote_currency: str | None = None
    fee_bps: Decimal = PAPER_FEE_BPS  # fee taker paper/shadow (konservatif bila tak terverifikasi)
    min_order_quote: Decimal | None = None  # nilai order minimum umum, dalam quote_currency
    rate_limit_per_min: int | None = None  # batas laju publik per IP yang divalidasi; None = tidak
    cdn_max_age_s: int = 0  # umur maks data dari cache CDN bursa (Cache-Control max-age)


def _binance(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return BinancePublicSource(base_url=url or BINANCE_URL, clock=clock)


def _bybit(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return BybitPublicSource(base_url=url or BYBIT_URL, clock=clock)


def _okx(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return OkxPublicSource(base_url=url or OKX_URL, clock=clock)


def _indodax(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return IndodaxPublicSource(base_url=url or INDODAX_URL, clock=clock)


def _tokocrypto(url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return TokocryptoPublicSource(base_url=url or TOKOCRYPTO_URL, clock=clock)


# Bybit (order kondisional/TP-SL spot) dan OKX (algo order trigger/conditional spot) punya stop
# native di spot; adapter live bursa selain Binance ditunda sampai operator punya akun dan kunci
# (B50).
SPOT_EXCHANGES: Mapping[str, SpotExchange] = MappingProxyType(
    {
        "binance": SpotExchange(
            _binance,
            native_stop=True,
            live_adapter=True,
            label="Binance",
            default_base_url=BINANCE_URL,
        ),
        "bybit": SpotExchange(
            _bybit, native_stop=True, live_adapter=False, label="Bybit", default_base_url=BYBIT_URL
        ),
        "okx": SpotExchange(
            _okx, native_stop=True, live_adapter=False, label="OKX", default_base_url=OKX_URL
        ),
        # Indodax: trade API hanya limit/market (tanpa stop native); fee taker 0.2% dan min order
        # 10.000 IDR dari /api/pairs; ticker/depth lewat cache CDN max-age 30 s.
        "indodax": SpotExchange(
            _indodax,
            native_stop=False,
            live_adapter=False,
            label="Indodax",
            default_base_url=INDODAX_URL,
            quote_currency="IDR",
            fee_bps=Decimal(20),
            min_order_quote=Decimal(10_000),
            rate_limit_per_min=INDODAX_RATE_LIMIT,
            cdn_max_age_s=30,
        ),
        # Tokocrypto: STOP_LOSS_LIMIT di orderTypes; min notional BTC_IDR 20.000 IDR. Fee tidak
        # ada di API publik: 0.2% sebagai asumsi konservatif.
        "tokocrypto": SpotExchange(
            _tokocrypto,
            native_stop=True,
            live_adapter=False,
            label="Tokocrypto",
            default_base_url=TOKOCRYPTO_URL,
            quote_currency="IDR",
            fee_bps=Decimal(20),
            min_order_quote=Decimal(20_000),
        ),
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
