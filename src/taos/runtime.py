"""Perakitan runtime paper dari profil: market data, paper venue, Risk Engine, OMS, guardian.

Dipakai `taos run` dan, saat `taos run` tidak berjalan, jalur darurat `taos panic`. Penanda
`run.lock` (fcntl) di folder profil menunjukkan proses `taos run` yang aktif (P18: satu pemilik).
"""

import fcntl
import logging
import os
import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

from taos.config.loader import config_hash, load_config
from taos.config.profile import ProfilePaths, profile_paths
from taos.config.schema import TaosConfig, VenueConfig
from taos.domain.types import Candle, OrderBook, PriceQuote
from taos.journal import db
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.cache import MarketCache
from taos.marketdata.exchanges import (
    DEFAULT_EXCHANGE,
    PAPER_FEE_BPS,
    SPOT_EXCHANGES,
    spot_exchange,
)
from taos.marketdata.feed import PriceFeed
from taos.marketdata.hyperliquid_public import DEFAULT_BASE_URL as HL_BASE_URL
from taos.marketdata.hyperliquid_public import HyperliquidPublicSource
from taos.marketdata.indicators import atr
from taos.marketdata.source import MarketDataError, MarketDataSource, timeframe_delta
from taos.obs import activity
from taos.oms.clock_drift import ClockDriftMonitor, server_clock_of
from taos.oms.costs import LlmCostLedger
from taos.oms.guardian import StopGuardian
from taos.oms.journal import OmsJournal
from taos.oms.oms import Oms
from taos.oms.panic import KillSwitchMonitor
from taos.oms.periodic import Periodic
from taos.oms.pnl import PnlRecorder
from taos.oms.reconcile import RECONCILE_MAX_AGE_S, ReconcileLoop
from taos.oms.snapshot_builder import SnapshotBuilder
from taos.oms.sync_loop import SyncLoop, sync_interval_s
from taos.risk.engine import RiskEngine
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import RiskLimits, VenueKind
from taos.runtime_dex import dex_source, dex_tokens, jupiter_settings, paper_dex_venue
from taos.runtime_feeds import build_feeds
from taos.venues.base import Venue, VenueCapabilities
from taos.venues.paper import PaperVenue
from taos.venues.paper_dex import QuoteDexVenue
from taos.venues.paper_perp import PaperPerpVenue

_log = logging.getLogger("taos.runtime")
LOCK_FILE = "run.lock"
ATR_TIMEFRAME = "1h"
ATR_PERIOD = 14
PAPER_PERP_FEE_BPS = Decimal("4.5")  # fee taker perps Hyperliquid tier dasar
# DEX (F7): fee pool sudah di dalam quote Jupiter/Uniswap; angka ini hanya estimasi biaya untuk Risk
# Engine (fee pool umum ~0.3% plus fee jaringan), bukan fee yang ditagih paper venue.
PAPER_DEX_FEE_BPS = Decimal(30)
BINANCE_DATA_URL = "https://data-api.binance.vision"


class RuntimeConfigError(Exception):
    """Konfigurasi runtime tidak bisa dirakit (mis. tidak ada venue paper)."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class LiveMarket:
    """MarketView untuk risk/OMS: quote dari feed, book on-demand, ATR dari candle tertutup."""

    def __init__(
        self,
        source: MarketDataSource,
        feed: PriceFeed,
        *,
        cache: MarketCache | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._source = source
        self._feed = feed
        self._cache = cache
        self._clock = clock
        self._atr: dict[str, tuple[datetime, Decimal | None]] = {}

    @property
    def source_venue(self) -> str:
        """Nama venue sumber data (kunci cache candle), bisa beda dari venue eksekusi."""
        return self._source.venue

    @property
    def source_base_url(self) -> str | None:
        """Base URL REST sumber data (None bila tak ada): membedakan mainnet dari testnet."""
        url = getattr(self._source, "base_url", None)
        return url if isinstance(url, str) else None

    def quote(self, symbol: str) -> PriceQuote | None:
        return self._feed.latest(symbol)

    def funding_rate(self, symbol: str) -> Decimal:
        """Perps (F6): rate funding per jam dari sumber data; spot tidak punya funding."""
        source = getattr(self._source, "funding_rate", None)
        if not callable(source):
            raise ValueError("funding rates exist only on perpetual-futures venues")
        return cast("Decimal", source(symbol))

    def book(self, symbol: str) -> OrderBook | None:
        try:
            return self._source.order_book(symbol)
        except MarketDataError as exc:
            _log.warning("order book for %s unavailable: %s", symbol, exc)
            return None  # R7/R13 menolak tanpa book (fail-closed)

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        """Untuk tool `market`: candle terbaru dari sumber; yang tertutup disimpan ke cache."""
        try:
            candles = self._fetch(symbol, timeframe, limit)
        except MarketDataError as exc:
            raise ValueError(f"candles for {symbol} unavailable: {exc}") from None
        if self._cache is not None:
            self._cache.upsert([c for c in candles if c.closed])
        return candles

    def closed_candles(
        self, symbol: str, timeframe: str, end: datetime, count: int
    ) -> list[Candle]:
        """Memori trade (FR-MEM-03): paling banyak `count` candle yang sudah TUTUP pada `end`
        (open + timeframe <= end), tanpa lookahead. Masa lalu dari cache; untuk "sekarang"
        cache disegarkan dulu dari sumber (candle tertutup ikut di-cache)."""
        step = timeframe_delta(timeframe)
        fresh: list[Candle] = []
        if end >= self._clock() - step:
            try:
                fresh = self.candles(symbol, timeframe, count + 1)
            except ValueError as exc:
                _log.warning("candles for %s unavailable: %s", symbol, exc)
        if self._cache is None:
            rows = fresh
        else:
            start = end - step * (count + 1)
            rows = self._cache.candles(self._source.venue, symbol, timeframe, start, end)
        return [c for c in rows if c.closed and c.open_time + step <= end][-count:]

    def _fetch(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        """Satu pengambilan candle dari sumber = satu span `data` di Monitor Live."""
        with activity.span("data", "candles", symbol=symbol, timeframe=timeframe,
                           venue=self._source.venue) as span:  # fmt: skip
            candles = self._source.candles(symbol, timeframe, limit=limit)
            span.note(count=len(candles))
        return candles

    def atr(self, symbol: str) -> Decimal | None:
        now = self._clock()
        cached = self._atr.get(symbol)
        if cached is not None and now - cached[0] < timedelta(minutes=5):
            return cached[1]
        value = self._compute_atr(symbol)
        self._atr[symbol] = (now, value)
        return value

    def _compute_atr(self, symbol: str) -> Decimal | None:
        try:
            candles = self._fetch(symbol, ATR_TIMEFRAME, ATR_PERIOD * 3)
        except MarketDataError as exc:
            _log.warning("candles for %s unavailable: %s", symbol, exc)
            return None
        closed = [c for c in candles if c.closed]
        if self._cache is not None:
            self._cache.upsert(closed)
        series = atr(closed, ATR_PERIOD)
        return series[-1] if series else None


@dataclass
class TradingRuntime:
    """Runtime satu profil: venue (paper, shadow, atau live) di belakang OMS yang sama."""

    paths: ProfilePaths
    config: TaosConfig
    connection: sqlite3.Connection
    venue: Venue
    feed: PriceFeed
    guardian_feed: PriceFeed
    market: LiveMarket
    oms: Oms
    guardian: StopGuardian
    monitor: KillSwitchMonitor
    cache: MarketCache | None
    pnl: PnlRecorder
    reconciler: ReconcileLoop
    syncer: SyncLoop
    # Dead-man switch venue (F6L-3, B40); None untuk venue tanpa cancel_on_disconnect.
    deadman: Periodic | None = None
    # Pergeseran jam vs venue (PRD 8.3 butir 5); None = venue tanpa jam server ("not checked").
    clock_check: Periodic | None = None

    def start(self) -> None:
        if self.deadman is not None:
            self.deadman.start()  # tenggat dipasang sebelum loop trading berjalan
        self.feed.start()
        self.guardian_feed.start()
        self.guardian.start()
        self.monitor.start()
        self.pnl.start()
        self.reconciler.start()
        self.syncer.start()
        if self.clock_check is not None:
            self.clock_check.start()

    def stop(self) -> None:
        loops = (self.syncer, self.reconciler, self.pnl, self.monitor, self.guardian)
        if self.clock_check is not None:
            self.clock_check.stop()
        for component in (*loops, self.guardian_feed, self.feed):
            component.stop()
        if self.deadman is not None:
            # Terakhir: loop trading sudah berhenti; jadwal pembatalan dihapus (deadman.py).
            self.deadman.stop()

    def close(self) -> None:
        self.stop()
        if self.cache is not None:
            self.cache.close()
        self.connection.close()


PaperRuntime = TradingRuntime  # nama lama, dipakai pemanggil paper


def paper_venue_name(config: TaosConfig) -> str:
    names = [name for name, venue in config.venues.items() if venue.type == "paper"]
    if not names:
        raise RuntimeConfigError("no paper venue configured in 'venues'")
    return names[0]


def build_paper_runtime(  # noqa: PLR0913 - keyword-only, injeksi test
    profile: str,
    *,
    source: MarketDataSource | None = None,
    clock: Callable[[], datetime] = _utcnow,
    with_cache: bool = True,
    reconcile_on_start: bool = True,
    config: TaosConfig | None = None,
) -> PaperRuntime:
    paths = profile_paths(profile)
    # Pemanggil yang sudah memuat config meneruskannya: satu sumber kebenaran per proses.
    config = config or load_config(paths.config)
    name = paper_venue_name(config)
    market_source = source or public_source(config, clock=clock)
    connection = db.open_database(paths.trades_db, "trades", check_same_thread=False)
    venue, fee_bps = _paper_venue(config, name, market_source, connection, clock)
    venue.seed_balance(config.base_currency, config.equity_allocation)
    return assemble_runtime(
        paths,
        config,
        AssemblySpec(name, venue, "paper", fee_bps / 10_000, market_source, connection),
        clock=clock,
        with_cache=with_cache,
        reconcile_on_start=reconcile_on_start,
    )


def public_source(
    config: TaosConfig, *, clock: Callable[[], datetime] = _utcnow
) -> MarketDataSource:
    """Data pasar publik untuk venue paper profil: dipakai `taos run` dan `taos backtest`."""
    return venue_public_source(config, config.venues[paper_venue_name(config)], clock=clock)


def venue_public_source(
    config: TaosConfig, venue: VenueConfig, *, clock: Callable[[], datetime] = _utcnow
) -> MarketDataSource:
    """Data publik untuk satu venue: perps → Hyperliquid, DEX → quote DEX, spot → bursanya.

    Satu tempat untuk runtime, backtest, dan baseline `taos report` agar simbol venue (mis.
    `BTC/USDC:USDC`) tidak pernah dikirim ke API bursa lain."""
    base_url = config.marketdata.base_url
    if venue.market == "perp":
        # Paper perps (F6, B33/B34): data publik Hyperliquid, termasuk funding untuk simulasi.
        return HyperliquidPublicSource(base_url=base_url or HL_BASE_URL, clock=clock)
    if venue.chain is not None:
        # DEX (F7): harga dari quote DEX nyata (Jupiter / Uniswap v3), candle dari acuan Binance.
        binance = BinancePublicSource(base_url=base_url or BINANCE_DATA_URL, clock=clock)
        return dex_source(venue, binance, clock, max_quote_age_s=config.risk.max_price_age_s)
    return spot_public_source(venue, base_url, clock=clock)


def spot_public_source(
    venue: VenueConfig, base_url: str | None, *, clock: Callable[[], datetime] = _utcnow
) -> MarketDataSource:
    """Data publik bursa spot venue (B50): tabel `SPOT_EXCHANGES`, bawaan Binance.

    `base_url` (= `marketdata.base_url`) adalah mirror Binance, jadi hanya dipakai untuk Binance;
    bursa lain hanya menerima `venues.<nama>.base_url`.
    """
    # Exchange tak dikenal tetap memakai Binance seperti sebelum B50.
    binance = SPOT_EXCHANGES[DEFAULT_EXCHANGE]
    entry = spot_exchange(venue.exchange) or binance
    fallback = base_url if entry is binance else None
    return entry.source(venue.base_url or fallback, clock)


__all__ = [
    "PAPER_FEE_BPS",
    "dex_tokens",
    "jupiter_settings",
]  # dipakai ulang test/CLI lewat `taos.runtime`


def _paper_venue(
    config: TaosConfig,
    name: str,
    source: MarketDataSource,
    connection: sqlite3.Connection,
    clock: Callable[[], datetime],
) -> tuple[PaperVenue, Decimal]:
    venue_config = config.venues[name]
    fee_bps = paper_fee_bps(venue_config)
    if venue_config.chain is not None:
        return _paper_dex_venue(config, name, source, connection, clock), fee_bps
    native = paper_native_stop(venue_config.exchange)
    if venue_config.market == "perp":
        venue = PaperPerpVenue(name, source, connection, native_stop=native,
                               fee_bps=fee_bps, clock=clock)  # fmt: skip
        return venue, fee_bps
    capabilities = VenueCapabilities(native_stop=native)
    return PaperVenue(name, source, connection, capabilities=capabilities,
                      fee_bps=fee_bps, clock=clock), fee_bps  # fmt: skip


def paper_fee_bps(venue: VenueConfig) -> Decimal:
    """Fee taker venue paper: estimasi DEX, perps Hyperliquid, atau fee bursa spot di tabel B50.

    Satu sumber untuk `taos run` dan bawaan `--fee-bps` harness backtest."""
    if venue.chain is not None:
        return PAPER_DEX_FEE_BPS
    if venue.market == "perp":
        return PAPER_PERP_FEE_BPS
    entry = spot_exchange(venue.exchange)
    return entry.fee_bps if entry is not None else PAPER_FEE_BPS


def _paper_dex_venue(
    config: TaosConfig,
    name: str,
    source: MarketDataSource,
    connection: sqlite3.Connection,
    clock: Callable[[], datetime],
) -> QuoteDexVenue:
    try:
        venue = paper_dex_venue(config, name, source, connection, clock)
    except MarketDataError as exc:
        raise RuntimeConfigError(f"venue '{name}': on-chain token check failed: {exc}") from None
    if venue is None:
        provider = "Jupiter" if config.venues[name].chain == "solana" else "Uniswap v3"
        raise RuntimeConfigError(f"venue '{name}' is a DEX venue and needs {provider} market data")
    return venue


@dataclass(frozen=True)
class AssemblySpec:
    name: str
    venue: Venue
    venue_kind: VenueKind
    fee_rate: Decimal
    source: MarketDataSource
    connection: sqlite3.Connection


def assemble_runtime(  # noqa: PLR0913 - perakitan bersama paper dan live
    paths: ProfilePaths,
    config: TaosConfig,
    spec: AssemblySpec,
    *,
    clock: Callable[[], datetime],
    with_cache: bool,
    reconcile_on_start: bool,
) -> TradingRuntime:
    """Feed, market view, journal, Risk Engine, OMS, guardian, monitor, dan pencatat PnL."""
    name, venue, connection, market_source = spec.name, spec.venue, spec.connection, spec.source
    profile = paths.name
    symbols = config.risk.allowlist.get(name, ())
    # Feed terpisah untuk stop guardian (FR-MD-05); WebSocket + fallback REST bila diaktifkan (B51).
    # Jaringan stream mengikuti sumber REST ini sendiri (M2), bukan flag venue terpisah.
    feed, guardian_feed = build_feeds(config, market_source, symbols, clock=clock)
    cache = MarketCache.open(paths.market_db) if with_cache else None
    market = LiveMarket(market_source, feed, cache=cache, clock=clock)
    journal = OmsJournal(connection, clock=clock)
    killswitch = KillSwitchStore(connection, clock=clock)
    builder = SnapshotBuilder(
        config=config,
        venue=venue,
        venue_kind=spec.venue_kind,
        journal=journal,
        market=market,
        killswitch=killswitch,
        fee_rate=spec.fee_rate,
        clock=clock,
        # R17: biaya LLM hari ini dari llm_costs (ledger dibuat setelah OMS, memakai lock-nya).
        llm_cost=lambda: costs.today(),  # noqa: PLW0108 - `costs` dirakit setelah builder
        reconcile_max_age=timedelta(seconds=RECONCILE_MAX_AGE_S),
    )
    engine = RiskEngine(RiskLimits.from_config(config), config_hash=config_hash(config))
    oms = Oms(
        profile=profile,
        venue=venue,
        engine=engine,
        journal=journal,
        builder=builder,
        killswitch=killswitch,
        clock=clock,
    )
    costs = LlmCostLedger.for_oms(oms, clock=clock)
    guardian = StopGuardian(
        oms, guardian_feed, stop_attach_timeout_s=config.risk.stop_attach_timeout_s, clock=clock
    )
    runtime = TradingRuntime(
        paths,
        config,
        connection,
        venue,
        feed,
        guardian_feed,
        market,
        oms,
        guardian,
        KillSwitchMonitor(oms),
        cache,
        PnlRecorder(oms, clock=clock),
        ReconcileLoop(oms, clock=clock, kill_after_s=config.risk.reconcile_kill_after_s),
        SyncLoop(
            oms,
            interval_s=sync_interval_s(config.risk.stop_attach_timeout_s),
            clock=clock,
            before_sync=venue.process_market if isinstance(venue, PaperVenue) else None,
        ),
        clock_check=clock_drift_monitor(oms, config, clock=clock),
    )
    if reconcile_on_start:
        feed.poll_once()
        guardian_feed.poll_once()
        # Rekonsiliasi pertama lewat loop: putaran berkala berikutnya 60 detik setelahnya.
        runtime.reconciler.tick()
    return runtime


def clock_drift_monitor(
    oms: Oms, config: TaosConfig, *, clock: Callable[[], datetime]
) -> ClockDriftMonitor | None:
    """Pemeriksa jam vs venue (PRD 8.3 butir 5), atau None bila venue tidak punya jam server."""
    server_time = server_clock_of(oms.venue)
    if server_time is None:
        # Paper: jam simulasi = jam lokal. Venue live tanpa endpoint waktu yang andal tidak
        # ditebak dari timestamp lain; operator diberi tahu bahwa ini tidak diperiksa.
        level = logging.INFO if oms.builder.venue_kind == "paper" else logging.WARNING
        _log.log(level, "clock drift vs %s: not checked (no venue server time)", oms.venue.name)
        return None
    return ClockDriftMonitor(oms, server_time, max_drift_s=config.risk.max_clock_drift_s,
                             clock=clock)  # fmt: skip


def paper_native_stop(exchange: str | None) -> bool:
    # Paper meniru venue target: bursa spot bertanda native_stop (Binance, Bybit, OKX) dan
    # Hyperliquid punya stop native; lainnya tidak.
    if exchange == "hyperliquid":
        return True
    entry = spot_exchange(exchange)
    return entry is not None and entry.native_stop


# --- lock profil: satu pemilik per profil (P18) --------------------------------------------


class ProfileBusyError(RuntimeConfigError):
    """Profil sedang dimiliki proses lain (`taos run` atau panic darurat)."""


@contextmanager
def profile_lock(paths: ProfilePaths) -> Generator[None]:
    """Lock eksklusif `run.lock` (fcntl): dilepas otomatis oleh OS jika proses mati.

    Berbeda dengan file pid biasa, lock ini tidak bisa basi dan tidak tertipu pid yang dipakai
    ulang (review silang B15).
    """
    path = paths.root / LOCK_FILE
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProfileBusyError(f"profile '{paths.name}' is in use by another process") from None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        os.close(fd)  # menutup fd melepas lock


def running_pid(paths: ProfilePaths) -> int | None:
    """PID pemegang lock profil saat ini, atau None jika tidak ada yang memegang."""
    path = paths.root / LOCK_FILE
    if not path.exists():
        return None
    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            content = path.read_text(encoding="utf-8").strip()
            return int(content) if content.isdigit() else -1
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)
