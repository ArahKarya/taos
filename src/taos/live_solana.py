"""Perakitan venue Solana live (F7-3, #130) untuk `build_live_runtime`.

Urutan startup (semua kegagalan = `RuntimeConfigError`, fail-closed sebelum loop trading jalan):
1. genesis hash RPC = cluster yang ditulis di config (`cluster: devnet` default; mainnet hanya
   bila ditulis eksplisit), sehingga URL yang salah tidak diam-diam menunjuk cluster lain;
2. `taos signer` menjawab pubkey (kunci tidak pernah dibaca proses ini, B43);
3. venue dirakit dengan quote Jupiter yang sama dengan feed harga (budget laju bersama).

Swap live hanya bila `signer.allow_swap` DAN `live_swaps_acknowledged` (B45). Selama mati,
kill/panic tidak bisa menjual posisi DEX: venue menolak setiap swap dan operator harus menutup
posisi DEX secara manual (catatan startup dan `swaps_disabled_notice` menyebutkannya).
"""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, profile_paths
from taos.config.schema import SOLANA_RPC_URLS, TaosConfig, VenueConfig
from taos.config.secrets import SecretsError, load_secrets
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.jupiter import DEFAULT_BASE_URL as JUPITER_BASE_URL
from taos.marketdata.jupiter import JupiterQuoteSource
from taos.runtime import BINANCE_DATA_URL, RuntimeConfigError, dex_tokens, jupiter_settings
from taos.signer.client import SignerClient, SignerUnavailableError
from taos.venues.base import VenueError
from taos.venues.solana_dex import DexRpc, LiveDexSettings, SolanaDexVenue, SwapBuilder, TxSigner
from taos.venues.solana_jupiter import JupiterSwapBuilder
from taos.venues.solana_rpc import SolanaRpc
from taos.venues.solana_selftest import (
    DEFAULT_LAMPORTS,
    DEVNET_GENESIS,
    MAINNET_GENESIS,
    SelftestReport,
    SelftestRpc,
    run_transfer_self,
)
from taos.venues.solana_swaps import SwapStore

EXPECTED_GENESIS = {"devnet": DEVNET_GENESIS, "mainnet": MAINNET_GENESIS}
_log = logging.getLogger("taos.venues.solana")


class LiveSolanaRpc(DexRpc, Protocol):
    def genesis_hash(self) -> str: ...


@dataclass(frozen=True)
class SolanaParts:
    signer: TxSigner
    rpc: LiveSolanaRpc
    builder: SwapBuilder | None = None  # None = Jupiter `/swap` dengan slot jalur order feed


SolanaFactory = Callable[[ProfilePaths, VenueConfig], SolanaParts]


def default_solana_parts(paths: ProfilePaths, venue_config: VenueConfig) -> SolanaParts:
    rpc = SolanaRpc(resolve_rpc_url(paths, venue_config))
    return SolanaParts(SignerClient.for_profile(paths), rpc)


def resolve_rpc_url(paths: ProfilePaths, venue_config: VenueConfig) -> str:
    """URL RPC: dari .env profil bila `rpc_url_env` (kunci penyedia tidak di config), selain itu
    dari config/cluster. Nilai dari .env didaftarkan ke redaksi log oleh `load_secrets`."""
    if venue_config.rpc_url_env is None:
        return venue_config.solana_rpc_url
    try:
        url = load_secrets(paths.env).get(venue_config.rpc_url_env)
    except (SecretsError, KeyError) as exc:
        raise RuntimeConfigError(f"Solana RPC URL from .env unavailable: {exc}") from None
    if not url.startswith("https://"):
        raise RuntimeConfigError(f"{venue_config.rpc_url_env} in .env must be an https:// URL")
    return url


def rpc_host(url: str) -> str:
    """Hanya skema + host untuk pesan/log: path, query, dan userinfo bisa memuat kunci (M4)."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname or '?'}"


def is_solana(venue_config: VenueConfig) -> bool:
    return venue_config.type == "solana"


def swaps_enabled(config: TaosConfig, venue_config: VenueConfig) -> bool:
    return config.signer.allow_swap and venue_config.live_swaps_acknowledged


def swaps_disabled_notice(config: TaosConfig) -> str | None:
    """Pesan operator bila profil punya venue Solana live dengan swap mati (panic/kill)."""
    for name, venue in config.venues.items():
        if is_solana(venue) and not swaps_enabled(config, venue):
            return (f"{name}: live swaps are disabled, so TAOS cannot sell DEX positions; close"
                    " them manually in the wallet (see docs/runbook-solana-live.md)")  # fmt: skip
    return None


def solana_source(
    config: TaosConfig, venue_config: VenueConfig, *, clock: Callable[[], datetime]
) -> JupiterQuoteSource:
    """Quote Jupiter publik (selalu mainnet; Jupiter tidak punya devnet) + candle acuan."""
    reference = BinancePublicSource(base_url=config.marketdata.base_url or BINANCE_DATA_URL,
                                    clock=clock)  # fmt: skip
    return JupiterQuoteSource(
        dex_tokens(venue_config), reference,
        settings=jupiter_settings(venue_config, max_quote_age_s=config.risk.max_price_age_s),
        base_url=venue_config.base_url or JUPITER_BASE_URL, clock=clock,
    )  # fmt: skip


def connect_solana(  # noqa: PLR0913 - keyword-only selain identitas, injeksi test
    name: str,
    config: TaosConfig,
    paths: ProfilePaths,
    *,
    connection: sqlite3.Connection,
    source: JupiterQuoteSource,
    factory: SolanaFactory,
    clock: Callable[[], datetime],
    notify: Callable[[str], None] | None = None,
) -> tuple[SolanaDexVenue, str]:
    venue_config = config.venues[name]
    parts = factory(paths, venue_config)
    _check_cluster(name, venue_config, parts.rpc)
    try:
        wallet = parts.signer.pubkey()
    except SignerUnavailableError as exc:
        raise RuntimeConfigError(f"{name}: {exc}; start `taos signer` first") from None
    builder = parts.builder or JupiterSwapBuilder(
        venue_config.base_url or JUPITER_BASE_URL,
        max_priority_fee_lamports=venue_config.priority_fee_lamports,
        slot=source.order_slot,
    )
    enabled = swaps_enabled(config, venue_config)
    settings = LiveDexSettings(
        swaps_enabled=enabled, slippage_bps=venue_config.slippage_bps,
        emergency_slippage_pct=config.risk.emergency_slippage_pct,
        confirm_timeout=timedelta(seconds=venue_config.confirm_timeout_s),
        sol_fee_reserve=venue_config.sol_fee_reserve,
        stuck_alert_after=timedelta(minutes=venue_config.stuck_swap_alert_min),
    )  # fmt: skip
    venue = SolanaDexVenue(name, source=source, builder=builder, signer=parts.signer,
                           rpc=parts.rpc, store=SwapStore(connection, name, clock=clock),
                           settings=settings, clock=clock, notify=notify)  # fmt: skip
    state = "ENABLED" if enabled else "DISABLED (orders are refused; close DEX positions manually)"
    note = f"Solana {venue_config.cluster} wallet {wallet}; live swaps {state}"
    return venue, note + "".join(f"; WARNING {w}" for w in _token_account_warnings(name, venue))


def _token_account_warnings(name: str, venue: SolanaDexVenue) -> tuple[str, ...]:
    """Sekali saat start: saldo token di luar ATA tidak dihitung `balances` (diperingatkan)."""
    try:
        warnings = venue.token_account_warnings()
    except VenueError as exc:
        warnings = (f"token account check skipped: {exc}",)
    for warning in warnings:
        _log.warning("%s: %s", name, warning)
    return warnings


def _check_cluster(name: str, venue_config: VenueConfig, rpc: LiveSolanaRpc) -> None:
    try:
        genesis = rpc.genesis_hash()
    except VenueError as exc:
        raise RuntimeConfigError(f"{name}: Solana RPC unreachable: {exc}") from None
    if genesis != EXPECTED_GENESIS[venue_config.cluster]:
        host = "the .env RPC" if venue_config.rpc_url_env else rpc_host(venue_config.solana_rpc_url)
        raise RuntimeConfigError(
            f"{name}: RPC {host} is not Solana {venue_config.cluster} (genesis {genesis});"
            " fix rpc_url or cluster"
        )


def selftest_rpc_url(config: TaosConfig, paths: ProfilePaths) -> str:
    """RPC venue Solana live profil bila ada, selain itu RPC publik devnet."""
    for venue in config.venues.values():
        if is_solana(venue):
            return resolve_rpc_url(paths, venue)
    return SOLANA_RPC_URLS["devnet"]


def selftest_profile(
    profile: str,
    *,
    lamports: int = DEFAULT_LAMPORTS,
    rpc: SelftestRpc | None = None,
    signer: TxSigner | None = None,
) -> SelftestReport:
    """`taos signer-selftest`: transfer_self devnet lewat `taos signer` profil ini (B45)."""
    paths = profile_paths(profile)
    config = load_config(paths.config)
    client = rpc or SolanaRpc(selftest_rpc_url(config, paths))
    return run_transfer_self(signer or SignerClient.for_profile(paths), client, lamports=lamports)
