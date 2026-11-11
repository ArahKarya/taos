"""Perakitan venue live Hyperliquid perps (F6L-3) untuk `build_live_runtime`.

Urutan startup: mainnet ditolak sebelum rahasia dibaca (B37) -> rahasia -> klien CCXT -> bukti
API wallet adalah agent akun utama (FR-VEN-06, B38; `ensure_agent_wallet` menolak start kecuali
operator mengakui) -> adapter `HyperliquidVenue`. Semua kegagalan menjadi `RuntimeConfigError`
dengan pesan yang sudah disensor modul setup (kunci tidak pernah ikut).

Shadow tidak didukung untuk Hyperliquid: `ShadowVenue` tidak meneruskan posisi dan event perps,
sehingga rekonsiliasi dan PnL shadow akan salah. B39 mengizinkan testnet langsung `live_micro`.
"""

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

from taos.config.schema import TaosConfig, VenueConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.marketdata.hyperliquid_public import HyperliquidPublicSource
from taos.runtime import RuntimeConfigError
from taos.venues.base import VenueError
from taos.venues.hyperliquid import HyperliquidClient, HyperliquidVenue
from taos.venues.hyperliquid_setup import (
    PostInfo,
    account_address,
    ensure_agent_wallet,
    info_poster,
    info_url,
)

# Fee taker perps Hyperliquid tier dasar (4.5 bps), untuk estimasi biaya R-check.
HL_FEE_RATE = Decimal("0.00045")

InfoFactory = Callable[[VenueConfig], PostInfo]
HlClientFactory = Callable[[VenueConfig, Secrets], object]


def refuse_unsupported(config: TaosConfig, name: str, venue_config: VenueConfig) -> None:
    """Penolakan yang tidak butuh jaringan maupun rahasia: mainnet (B37) dan mode shadow."""
    try:
        info_url(venue_config)
    except VenueError as exc:
        raise RuntimeConfigError(f"{name}: {exc}") from None
    emergency = config.risk.emergency_slippage_pct
    if venue_config.market_slippage_pct > emergency:
        # Juga ditegakkan di sini: config yang dirakit tanpa loader melewati validate (#124).
        raise RuntimeConfigError(
            f"{name}: market_slippage_pct {venue_config.market_slippage_pct} must be <="
            f" risk.emergency_slippage_pct {emergency}"
        )
    if config.mode == "shadow":
        raise RuntimeConfigError(
            f"{name}: shadow mode is not supported for Hyperliquid (perp positions and funding"
            " are not simulated); testnet profiles go straight to live_micro (B39)"
        )


def connect_hyperliquid(  # noqa: PLR0913 - keyword-only selain identitas, injeksi test
    name: str,
    config: TaosConfig,
    *,
    env_path: Path,
    client_factory: HlClientFactory,
    info_factory: InfoFactory = info_poster,
    clock: Callable[[], datetime],
) -> tuple[HyperliquidVenue, str]:
    venue_config = config.venues[name]
    refuse_unsupported(config, name, venue_config)
    try:
        secrets = load_secrets(env_path)
    except SecretsError as exc:
        raise RuntimeConfigError(str(exc)) from None
    try:
        client = cast("HyperliquidClient", client_factory(venue_config, secrets))
        note = ensure_agent_wallet(venue_config, secrets, info_factory(venue_config), now=clock())
        venue = HyperliquidVenue(
            name,
            client,
            account_address=account_address(secrets),
            slippage_pct=venue_config.market_slippage_pct,
            clock=clock,
        )
    except VenueError as exc:
        raise RuntimeConfigError(f"{name}: {exc}") from None
    return venue, note


def hyperliquid_source(
    venue_config: VenueConfig, *, clock: Callable[[], datetime]
) -> HyperliquidPublicSource:
    # Harga dari bursa yang sama dengan tempat order dieksekusi: testnet punya harga sendiri.
    return HyperliquidPublicSource(base_url=info_url(venue_config), clock=clock)
