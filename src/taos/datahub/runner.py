"""Menjalankan sinkronisasi nyata: lock penulis, klien HTTP bertempo, urutan seri, anggaran waktu.

Dipakai CLI (`taos data backfill`) dan proses anak job daemon. Tempo: jalur laju geser (pola
`taos.marketdata.dex_budget.RateLane`, sama dengan halaman backtest) supaya IP Pi tidak diblokir:
REST klines 2 halaman/detik, unduhan arsip 4/detik (env `TAOS_DATAHUB_PAGES_PER_S` /
`TAOS_DATAHUB_ARCHIVES_PER_S`, 1..10).
"""

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from taos.datahub import cooldown
from taos.datahub.errors import BanError
from taos.datahub.fetch import ArchiveClient
from taos.datahub.lock import writer_lock
from taos.datahub.names import DEFAULT_TIMEFRAMES, check_symbol, check_timeframe, hub_root
from taos.datahub.store import HubStore
from taos.datahub.sync import Event, Syncer, SyncResult
from taos.datahub.targets import Target
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.dex_budget import RateLane

PAGES_ENV = "TAOS_DATAHUB_PAGES_PER_S"
ARCHIVES_ENV = "TAOS_DATAHUB_ARCHIVES_PER_S"
DEFAULT_PAGES_PER_S = 2
DEFAULT_ARCHIVES_PER_S = 4
_COARSE_FIRST = tuple(reversed(DEFAULT_TIMEFRAMES))  # 1d dulu: chart punya data secepatnya

type Progress = Callable[[Event], None]
type SyncerFactory = Callable[[HubStore, Progress | None], Syncer]


@dataclass(frozen=True)
class SyncPlan:
    targets: tuple[Target, ...]
    symbol: str | None = None
    timeframe: str | None = None
    since: datetime | None = None
    budget_s: float | None = None
    refresh_only: bool = False


def _rate(env: str, default: int) -> int:
    raw = os.environ.get(env)
    if raw is not None and raw.isascii() and raw.isdigit() and 1 <= int(raw) <= 10:
        return int(raw)
    return default


def _lane(per_second: int, provider: str) -> Callable[[], None]:
    lane = RateLane(per_second, 1.0, time.monotonic, time.sleep, provider=provider)
    return lambda: lane.acquire(blocking=True)


def default_syncer(store: HubStore, progress: Progress | None) -> Syncer:
    archives = ArchiveClient(pace=_lane(_rate(ARCHIVES_ENV, DEFAULT_ARCHIVES_PER_S), "archive"))
    pace = _lane(_rate(PAGES_ENV, DEFAULT_PAGES_PER_S), "klines")
    # 418/429 menghentikan seluruh run: klien REST tidak mengulang sendiri (tanpa tempo).
    rest = BinancePublicSource(retry_rate_limited=False)
    return Syncer(store, archives, rest, pace=pace, progress=progress)


def series_to_sync(plan: SyncPlan) -> list[tuple[str, str]]:
    """(simbol, timeframe) yang dikerjakan: filter CLI di atas config, timeframe kasar dulu."""
    if plan.timeframe is not None:
        check_timeframe(plan.timeframe)
    if plan.symbol is not None:
        check_symbol(plan.symbol)
    found: dict[tuple[str, str], None] = {}
    targets = {t.symbol: t.timeframes for t in plan.targets}
    symbols = [plan.symbol] if plan.symbol is not None else sorted(targets)
    for symbol in symbols:
        timeframes = (
            (plan.timeframe,) if plan.timeframe is not None
            else targets.get(symbol, DEFAULT_TIMEFRAMES)
        )  # fmt: skip
        ordered = sorted(
            timeframes, key=lambda t: _COARSE_FIRST.index(t) if t in _COARSE_FIRST else 99
        )
        found.update(dict.fromkeys((symbol, tf) for tf in ordered))
    return list(found)


def run_sync(  # noqa: PLR0913 - rencana + injeksi test (akar, kemajuan, pabrik, jam)
    plan: SyncPlan,
    *,
    root: Path | None = None,
    progress: Progress | None = None,
    factory: SyncerFactory = default_syncer,
    monotonic: Callable[[], float] = time.monotonic,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[SyncResult]:
    """Satu penulis sekaligus (`HubBusyError` bila ada lain). Berhenti rapi saat anggaran habis.

    Cooldown ban aktif = `CooldownError`; ban baru di tengah run = cooldown dicatat lalu `BanError`
    naik (seluruh run berhenti, bukan hanya seri itu)."""
    store = HubStore(root or hub_root())
    deadline = None if plan.budget_s is None else monotonic() + plan.budget_s
    results: list[SyncResult] = []
    with writer_lock(store.root):
        cooldown.check(store.root, clock())
        store.clean_stale_temps()
        syncer = factory(store, progress)
        for symbol, timeframe in series_to_sync(plan):
            remaining = None if deadline is None else deadline - monotonic()
            if remaining is not None and remaining <= 0:
                break
            since = plan.since or (
                _latest_month_start(store, symbol, timeframe) if plan.refresh_only else None
            )
            if plan.refresh_only and since is None:
                continue  # belum pernah diisi: itu pekerjaan `backfill`
            try:
                results.append(syncer.sync(symbol, timeframe, since=since, budget_s=remaining))
            except BanError as exc:
                cooldown.record(store.root, exc, clock())
                raise
    return results


def _latest_month_start(store: HubStore, symbol: str, timeframe: str) -> datetime | None:
    infos = store.month_infos("binance", symbol, timeframe)
    return max(infos).start if infos else None
