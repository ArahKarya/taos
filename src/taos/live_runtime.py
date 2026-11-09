"""Runtime live (F3-2): mode `shadow` dan `live_micro` di atas Binance spot.

Perakitan sama dengan paper (`assemble_runtime`): OMS, Risk Engine, stop guardian, monitor kill
switch, dan pencatat PnL. Bedanya venue-nya adapter Binance (live_micro) atau pembungkus shadow
yang tidak pernah mengirim order. Sebelum apa pun berjalan, jam disinkronkan dan kunci diperiksa
tidak punya izin withdraw (FR-VEN-06). Mode `live` penuh ditolak sampai modal live diputuskan (T3).
"""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from taos.config.loader import load_config
from taos.config.profile import profile_paths
from taos.config.schema import TaosConfig, VenueConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.journal import db
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.source import MarketDataSource
from taos.oms.journal import OmsJournal
from taos.runtime import AssemblySpec, RuntimeConfigError, TradingRuntime, assemble_runtime
from taos.venues.base import Venue, VenueError
from taos.venues.binance import BinanceVenue, RawBinance
from taos.venues.binance_setup import build_client, ensure_withdrawals_disabled
from taos.venues.shadow import ShadowVenue

LIVE_MODES = frozenset({"shadow", "live_micro"})
TESTNET_DATA_URL = "https://testnet.binance.vision"
MAIN_DATA_URL = "https://data-api.binance.vision"
LIVE_FEE_RATE = Decimal("0.001")  # fee taker spot Binance standar, untuk estimasi biaya R-check

ClientFactory = Callable[[VenueConfig, Secrets], RawBinance]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def live_venue_name(config: TaosConfig) -> str:
    names = [n for n, v in config.venues.items() if v.type == "ccxt" and v.exchange == "binance"]
    if not names:
        raise RuntimeConfigError("no Binance venue configured (venues: {type: ccxt, ...})")
    return names[0]


def build_live_runtime(  # noqa: PLR0913 - keyword-only, injeksi test
    profile: str,
    *,
    config: TaosConfig | None = None,
    client_factory: ClientFactory = build_client,
    source: MarketDataSource | None = None,
    clock: Callable[[], datetime] = _utcnow,
    with_cache: bool = True,
    reconcile_on_start: bool = True,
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
    real, note = _connect(name, config, venue_config, paths.env, client_factory)
    venue: Venue = ShadowVenue(real) if config.mode == "shadow" else real
    market_source = source or BinancePublicSource(
        base_url=_data_url(config, venue_config), clock=clock
    )
    connection = db.open_database(paths.trades_db, "trades", check_same_thread=False)
    try:
        _refuse_reused_journal(connection, name)
        runtime = assemble_runtime(
            paths,
            config,
            AssemblySpec(name, venue, "ccxt", LIVE_FEE_RATE, market_source, connection),
            clock=clock,
            with_cache=with_cache,
            reconcile_on_start=reconcile_on_start,
        )
    except BaseException:
        connection.close()  # start gagal tidak boleh meninggalkan koneksi terbuka
        raise
    return runtime, note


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
    client = client_factory(venue_config, secrets)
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
