"""Runtime live: mode `shadow` dan `live_micro` di Binance spot (F3-2), Hyperliquid perps
testnet (F6L-3, hanya `live_micro`), atau venue DEX Solana (F7-3, `type: solana`, hanya
`live_micro`; swap live mati kecuali dua flag, lihat `live_solana.py`).

Perakitan sama dengan paper (`assemble_runtime`): OMS, Risk Engine, stop guardian, monitor kill
switch, dan pencatat PnL. Bedanya venue-nya adapter sungguhan (live_micro) atau pembungkus shadow
yang tidak pernah mengirim order. Sebelum apa pun berjalan, kunci diperiksa tidak bisa withdraw
(FR-VEN-06): Binance lewat izin API key, Hyperliquid lewat registrasi API wallet. Venue dengan
`cancel_on_disconnect` (Hyperliquid) mendapat dead-man switch (`deadman.py`, B40). Mode `live`
penuh ditolak sampai modal live diputuskan (T3).
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, profile_paths
from taos.config.schema import TaosConfig, VenueConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.deadman import cancel_open_entries, dead_man_for
from taos.gateway.outbox import queue_texts
from taos.journal import db
from taos.live_hyperliquid import (
    HL_FEE_RATE,
    InfoFactory,
    connect_hyperliquid,
    hyperliquid_source,
)
from taos.live_public import build_public_shadow
from taos.live_solana import (
    SolanaFactory,
    connect_solana,
    default_solana_parts,
    is_solana,
    solana_source,
)
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.exchanges import public_only_exchanges
from taos.marketdata.jupiter import JupiterQuoteSource
from taos.marketdata.source import MarketDataSource
from taos.oms.journal import OmsJournal
from taos.runtime import (
    PAPER_DEX_FEE_BPS,
    AssemblySpec,
    RuntimeConfigError,
    TradingRuntime,
    assemble_runtime,
    spot_public_source,
)
from taos.venues import binance_setup, hyperliquid_setup
from taos.venues.base import Venue, VenueError
from taos.venues.binance import BinanceVenue, RawBinance
from taos.venues.binance_setup import ensure_withdrawals_disabled
from taos.venues.hyperliquid import HyperliquidClient
from taos.venues.hyperliquid_setup import info_poster, is_hyperliquid
from taos.venues.shadow import ShadowVenue

LIVE_MODES = frozenset({"shadow", "live_micro"})
LIVE_EXCHANGES = frozenset({"binance", "hyperliquid"})
TESTNET_DATA_URL = "https://testnet.binance.vision"
MAIN_DATA_URL = "https://data-api.binance.vision"
LIVE_FEE_RATE = Decimal("0.001")  # fee taker spot Binance standar, untuk estimasi biaya R-check

LiveClient = RawBinance | HyperliquidClient
ClientFactory = Callable[[VenueConfig, Secrets], LiveClient]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def default_client(config: VenueConfig, secrets: Secrets) -> LiveClient:
    """Klien CCXT sesuai exchange venue (pabrik default `taos run`, panic, baseline)."""
    if is_hyperliquid(config):
        return cast("HyperliquidClient", hyperliquid_setup.build_client(config, secrets))
    return binance_setup.build_client(config, secrets)


def live_venue_name(config: TaosConfig) -> str:
    # Bursa data-publik saja (B50) ikut dikenali agar shadow tanpa akun bisa dirakit dan
    # live_micro ditolak dengan pesan yang jelas, bukan "tidak ada venue". Venue Solana live
    # (F7-3) dikenali dari `type: solana`.
    known = LIVE_EXCHANGES | public_only_exchanges()
    names = [
        n
        for n, v in config.venues.items()
        if (v.type == "ccxt" and v.exchange in known) or is_solana(v)
    ]
    if not names:
        raise RuntimeConfigError(
            f"no live venue configured (venues: {{type: ccxt, exchange: {'|'.join(sorted(known))}"
            ", ...} or {type: solana, chain: solana, ...})"
        )
    return names[0]


def live_public_source(
    config: TaosConfig, *, clock: Callable[[], datetime] = _utcnow
) -> MarketDataSource:
    """Data pasar publik venue live profil TANPA kunci dan tanpa venue (papan `--inline`, B57).

    Sumber yang sama dengan yang dipakai runtime live: harga testnet dari testnet, DEX dari
    quote Jupiter, bursa data-publik dari tabel B50."""
    venue_config = config.venues[live_venue_name(config)]
    if venue_config.exchange in public_only_exchanges():
        return spot_public_source(venue_config, config.marketdata.base_url, clock=clock)
    if is_solana(venue_config):
        return solana_source(config, venue_config, clock=clock)
    if is_hyperliquid(venue_config):
        return hyperliquid_source(venue_config, clock=clock)
    return BinancePublicSource(base_url=_data_url(config, venue_config), clock=clock)


@dataclass(frozen=True)
class _LiveVenue:
    venue: Venue
    note: str
    source: MarketDataSource
    fee_rate: Decimal


def build_live_runtime(  # noqa: PLR0913 - keyword-only, injeksi test
    profile: str,
    *,
    config: TaosConfig | None = None,
    client_factory: ClientFactory = default_client,
    source: MarketDataSource | None = None,
    clock: Callable[[], datetime] = _utcnow,
    with_cache: bool = True,
    reconcile_on_start: bool = True,
    info_factory: InfoFactory = info_poster,
    solana_factory: SolanaFactory = default_solana_parts,
) -> tuple[TradingRuntime, str]:
    """Runtime live dan catatan pemeriksaan izin withdraw (untuk ditampilkan ke operator)."""
    paths = profile_paths(profile)
    config = config or load_config(paths.config)
    if config.mode not in LIVE_MODES:
        raise RuntimeConfigError(
            f"mode {config.mode!r} is not a live mode here; use shadow or live_micro"
            + (" (full live needs the live capital decision T3)" if config.mode == "live" else "")
        )
    name = live_venue_name(config)
    venue_config = config.venues[name]
    if venue_config.exchange in public_only_exchanges():
        return build_public_shadow(paths, config, name, source=source, clock=clock,
                                   with_cache=with_cache,
                                   reconcile_on_start=reconcile_on_start)  # fmt: skip
    connection = db.open_database(paths.trades_db, "trades", check_same_thread=False)
    try:
        _refuse_reused_journal(connection, name)
        if is_solana(venue_config):
            live = _solana_venue(name, config, paths, connection, source=source,
                                 factory=solana_factory, clock=clock)  # fmt: skip
        else:
            live = _live_venue(
                name, config, paths.env, client_factory, info_factory, source=source, clock=clock
            )
        deadman = dead_man_for(
            live.venue, venue_config, clock=clock, notify=_operator_notice(paths.state_db, config)
        )
        if deadman is not None and reconcile_on_start:
            # Tenggat basi dari run yang crash tidak boleh membatalkan stop yang baru dipasang
            # ulang oleh rekonsiliasi startup (review #124): perbarui dulu. Gagal = hanya log.
            deadman.beat()
        runtime = assemble_runtime(
            paths,
            config,
            AssemblySpec(name, live.venue, "ccxt", live.fee_rate, live.source, connection),
            clock=clock,
            with_cache=with_cache,
            reconcile_on_start=reconcile_on_start,
        )
    except BaseException:
        connection.close()  # start gagal tidak boleh meninggalkan koneksi terbuka
        raise
    if deadman is not None:
        oms = runtime.oms
        deadman.guard(lambda: cancel_open_entries(oms))
    return replace(runtime, deadman=deadman), live.note


def _live_venue(  # noqa: PLR0913 - perakitan per exchange
    name: str,
    config: TaosConfig,
    env_path: Path,
    client_factory: ClientFactory,
    info_factory: InfoFactory,
    *,
    source: MarketDataSource | None,
    clock: Callable[[], datetime],
) -> _LiveVenue:
    venue_config = config.venues[name]
    if is_hyperliquid(venue_config):
        hl, note = connect_hyperliquid(
            name, config, env_path=env_path, client_factory=client_factory,
            info_factory=info_factory, clock=clock,
        )  # fmt: skip
        market = source or hyperliquid_source(venue_config, clock=clock)
        return _LiveVenue(hl, note, market, HL_FEE_RATE)
    real, note = _connect(name, config, venue_config, env_path, client_factory)
    venue: Venue = ShadowVenue(real) if config.mode == "shadow" else real
    market = source or BinancePublicSource(base_url=_data_url(config, venue_config), clock=clock)
    return _LiveVenue(venue, note, market, LIVE_FEE_RATE)


def _solana_venue(  # noqa: PLR0913 - keyword-only, injeksi test
    name: str,
    config: TaosConfig,
    paths: ProfilePaths,
    connection: sqlite3.Connection,
    *,
    source: MarketDataSource | None,
    factory: SolanaFactory,
    clock: Callable[[], datetime],
) -> _LiveVenue:
    venue_config = config.venues[name]
    if source is not None and not isinstance(source, JupiterQuoteSource):
        raise RuntimeConfigError(f"venue '{name}' is a DEX venue and needs Jupiter market data")
    market = source or solana_source(config, venue_config, clock=clock)
    venue, note = connect_solana(name, config, paths, connection=connection, source=market,
                                 factory=factory, clock=clock,
                                 notify=_operator_notice(paths.state_db, config))  # fmt: skip
    return _LiveVenue(venue, note, market, PAPER_DEX_FEE_BPS / 10_000)


def _operator_notice(state_db: Path, config: TaosConfig) -> Callable[[str], None] | None:
    """Peringatan dead-man ke outbox Telegram (level errors, #126); None bila notifikasi mati."""
    telegram = config.gateway.telegram
    recipients = telegram.allowed_user_ids
    if telegram.notify_level == "none" or not recipients:
        return None

    def notify(text: str) -> None:
        queue_texts(state_db, recipients, [text])

    return notify


def _refuse_reused_journal(connection: sqlite3.Connection, venue: str) -> None:
    """Start live pertama hanya di journal kosong (review silang #62).

    Journal bekas paper membawa puncak ekuitas dan posisi lain: drawdown palsu memicu kill switch,
    dan posisi lama bisa dicoba dijual di akun sungguhan.
    """
    journal = OmsJournal(connection)
    if journal.external_balances(venue) is not None:
        return  # sudah pernah start live/shadow di journal ini
    used = connection.execute(
        "SELECT (SELECT COUNT(*) FROM orders) + (SELECT COUNT(*) FROM positions)"
    ).fetchone()
    if used and int(used[0]) > 0:
        raise RuntimeConfigError(
            "this profile's journal already has trading history (e.g. from paper); create a new"
            " profile for shadow/live so equity, drawdown, and positions start clean"
        )
    # Tanpa order/posisi, snapshot PnL hanya sisa start yang gagal sebelum baseline tercatat
    # (atau paper yang tidak pernah men-trade): dibuang agar puncak R16 tidak palsu (review #62).
    with journal.transaction() as conn:
        conn.execute("DELETE FROM pnl_snapshots")


def _connect(
    name: str,
    config: TaosConfig,
    venue_config: VenueConfig,
    env_path: Path,
    client_factory: ClientFactory,
) -> tuple[BinanceVenue, str]:
    try:
        secrets = load_secrets(env_path)
    except SecretsError as exc:
        raise RuntimeConfigError(str(exc)) from None
    if not {"BINANCE_API_KEY", "BINANCE_API_SECRET"} <= secrets.available():
        raise RuntimeConfigError(f"BINANCE_API_KEY and BINANCE_API_SECRET are needed in {env_path}")
    client = cast("RawBinance", client_factory(venue_config, secrets))
    symbols = tuple(config.risk.allowlist.get(name, ()))
    venue = BinanceVenue(
        name, client, symbols, stop_limit_buffer_pct=config.risk.emergency_slippage_pct
    )
    try:
        venue.sync_clock()
        note = ensure_withdrawals_disabled(venue, venue_config)
    except VenueError as exc:
        raise RuntimeConfigError(f"{name}: {exc}") from None
    return venue, note


def _data_url(config: TaosConfig, venue_config: VenueConfig) -> str:
    # Harga harus dari bursa yang sama dengan tempat order dieksekusi: testnet punya harga sendiri.
    if venue_config.testnet:
        return TESTNET_DATA_URL
    return config.marketdata.base_url or MAIN_DATA_URL
