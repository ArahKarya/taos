"""`/profiles/{p}/data/coverage` (layar DATA): cakupan Data Hub, hanya-baca, tanpa jaringan.

Dashboard membaca parquet hub langsung (grup `taos-ui`, DuckDB di memori); tidak menulis apa pun
dan tidak pernah meminta daemon mengambil data dari bursa. Hasil di-cache singkat agar beberapa
tab/polling tidak memindai berkas berulang. Hub yang belum dibuat/izinnya salah = jawaban 200
dengan `root_ready: false` (layar menjelaskan), bukan error; berkas rusak = 503.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from taos.config.loader import ConfigError, load_config
from taos.dashboard.api_journal import Json, Result
from taos.dashboard.apictx import ProfileFiles, unavailable
from taos.datahub.coverage import SeriesCoverage, scan_coverage
from taos.datahub.errors import DataHubError
from taos.datahub.names import from_ms, hub_root, iso_z
from taos.datahub.store import READER_MEMORY_LIMIT
from taos.datahub.targets import targets_for_config

COVERAGE_TTL_S = 30.0
MAX_SERIES = 200
MAX_CACHED = 8


def _iso(ms: int | None) -> str | None:
    return None if ms is None else iso_z(from_ms(ms))


def _item(s: SeriesCoverage) -> Json:
    return {
        "source": s.source, "symbol": s.symbol, "timeframe": s.timeframe,
        "from": _iso(s.first_ms), "to": _iso(s.last_ms), "candles": s.candles,
        "expected": s.expected, "missing": s.missing, "gaps": s.gaps, "months": s.months,
        "bytes": s.bytes, "updated_at": _iso(s.updated_ms),
    }  # fmt: skip


def _configured(ctx: ProfileFiles) -> list[tuple[str, str, str]]:
    try:
        config = load_config(ctx.paths.config)
    except (ConfigError, OSError):
        return []
    return [(t.source, t.symbol, tf) for t in targets_for_config(config) for tf in t.timeframes]


def _build(root: Path, configured: list[tuple[str, str, str]]) -> Json:
    if not root.is_dir():
        return {"root_ready": False, "series": [], "totals": _totals([])}
    try:
        found = scan_coverage(
            root, configured=configured, limit=MAX_SERIES, memory_limit=READER_MEMORY_LIMIT
        )
    except DataHubError:
        raise unavailable("data hub files are not readable") from None
    return {"root_ready": True, "series": [_item(s) for s in found], "totals": _totals(found)}


def _totals(found: list[SeriesCoverage]) -> Json:
    return {
        "series": len(found),
        "candles": sum(s.candles for s in found),
        "missing": sum(s.missing for s in found),
        "bytes": sum(s.bytes for s in found),
    }


@dataclass
class CoverageCache:
    ttl_s: float = COVERAGE_TTL_S
    clock: Callable[[], float] = time.monotonic
    _items: dict[tuple[str, str], tuple[float, Json]] = field(
        default_factory=dict[tuple[str, str], tuple[float, Json]]
    )
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _flight: threading.Lock = field(default_factory=threading.Lock)

    def _fresh(self, key: tuple[str, str]) -> Json | None:
        with self._lock:
            found = self._items.get(key)
            if found is not None and self.clock() - found[0] < self.ttl_s:
                return found[1]
        return None

    def get(self, key: tuple[str, str], build: Callable[[], Json]) -> Json:
        """Satu pembangun sekaligus (single-flight): permintaan lain menunggu lalu memakai hasilnya,
        jadi banjir permintaan tidak memindai parquet berulang."""
        cached = self._fresh(key)
        if cached is not None:
            return cached
        with self._flight:
            cached = self._fresh(key)
            if cached is not None:
                return cached
            value = build()
            self._store(key, value)
            return value

    def _store(self, key: tuple[str, str], value: Json) -> None:
        with self._lock:
            self._items[key] = (self.clock(), value)
            while len(self._items) > MAX_CACHED:  # terbatas: satu entri per (profil, folder)
                del self._items[next(iter(self._items))]


CACHE = CoverageCache()


def coverage(ctx: ProfileFiles, cache: CoverageCache | None = None) -> Result:
    root = hub_root()
    key = (ctx.name, str(root))
    data = (cache or CACHE).get(key, lambda: _build(root, _configured(ctx)))
    return data, {}
