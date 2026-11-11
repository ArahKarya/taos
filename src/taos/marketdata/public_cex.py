"""Katalog CEX yang (sementara) hanya punya data publik: paper dan shadow tanpa akun (B50).

Satu baris per exchange. Perakitan runtime, backtest, validasi config, dan `taos doctor` membaca
tabel ini, jadi exchange baru cukup menambah baris (plus modul sumber datanya). Adapter order live
belum ada untuk exchange di sini: `live_micro`/`live` ditolak sampai operator punya akun dan kunci.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType

from taos.marketdata import indodax_public, tokocrypto_public
from taos.marketdata.source import MarketDataSource

SourceFactory = Callable[[str | None, Callable[[], datetime]], MarketDataSource]


@dataclass(frozen=True)
class PublicCex:
    exchange: str
    label: str
    quote_currency: str  # mata uang dasar profil yang wajib (pasangan ber-quote ini)
    native_stop: bool  # venue sungguhan punya stop native; paper menirunya
    fee_bps: Decimal  # fee taker untuk paper (konservatif bila tak terverifikasi)
    min_order_quote: Decimal  # nilai order minimum umum, dalam quote_currency (petunjuk validasi)
    default_base_url: str
    build: SourceFactory
    # Batas laju publik (permintaan/menit per IP); None = longgar/berbasis bobot, tidak divalidasi.
    rate_limit_per_min: int | None = None
    # Umur maks data yang boleh disajikan cache CDN venue (header Cache-Control max-age).
    cdn_max_age_s: int = 0


def _indodax(base_url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return indodax_public.IndodaxPublicSource(
        base_url=base_url or indodax_public.DEFAULT_BASE_URL, clock=clock
    )


def _tokocrypto(base_url: str | None, clock: Callable[[], datetime]) -> MarketDataSource:
    return tokocrypto_public.TokocryptoPublicSource(
        base_url=base_url or tokocrypto_public.DEFAULT_BASE_URL, clock=clock
    )


PUBLIC_CEX: Mapping[str, PublicCex] = MappingProxyType(
    {
        # Indodax: fee taker 0.2% dan min order 10.000 IDR dari /api/pairs; tanpa stop via API.
        "indodax": PublicCex(
            exchange="indodax",
            label="Indodax",
            quote_currency="IDR",
            native_stop=False,
            fee_bps=Decimal(20),
            min_order_quote=Decimal(10_000),
            default_base_url=indodax_public.DEFAULT_BASE_URL,
            build=_indodax,
            rate_limit_per_min=180,
            cdn_max_age_s=30,
        ),
        # Tokocrypto: STOP_LOSS_LIMIT ada di orderTypes; min notional 20.000 IDR (BTC_IDR). Fee
        # tidak tersedia di API publik: 0.2% dipakai sebagai asumsi konservatif.
        "tokocrypto": PublicCex(
            exchange="tokocrypto",
            label="Tokocrypto",
            quote_currency="IDR",
            native_stop=True,
            fee_bps=Decimal(20),
            min_order_quote=Decimal(20_000),
            default_base_url=tokocrypto_public.DEFAULT_BASE_URL,
            build=_tokocrypto,
        ),
    }
)


def public_cex(exchange: str | None) -> PublicCex | None:
    return PUBLIC_CEX.get(exchange or "")
