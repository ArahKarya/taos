"""Cakupan hub (dibaca dashboard dan `taos data status`): rentang, jumlah, celah, ukuran, waktu.

Hanya membaca. `expected` = jumlah candle bila rentang `first..last` utuh; `missing` = selisihnya
yang benar-benar hilang di antara candle yang ada (celah di dalam rentang), `gaps` = jumlah
lubang. Satu query DuckDB per seri (window `lag`), tanpa menaruh seluruh seri di memori Python.
"""

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import duckdb

from taos.datahub.errors import DataHubError, DataIntegrityError
from taos.datahub.names import (
    check_source,
    check_timeframe,
    from_fs_symbol,
    fs_symbol,
    step_ms,
)
from taos.datahub.store import connect, readable_paths

_GAPS = (
    "WITH t AS (SELECT CAST(epoch_ms(open_time) AS BIGINT) AS ms FROM read_parquet(?)),"
    " d AS (SELECT ms, ms - lag(ms) OVER (ORDER BY ms) AS gap FROM t)"
    " SELECT count(*), min(ms), max(ms), count(*) FILTER (WHERE gap > ?),"
    " coalesce(sum(gap // ? - 1) FILTER (WHERE gap > ?), 0) FROM d"
)


@dataclass(frozen=True)
class SeriesCoverage:
    source: str
    symbol: str
    timeframe: str
    first_ms: int | None
    last_ms: int | None
    candles: int
    expected: int
    missing: int
    gaps: int
    months: int
    bytes: int
    updated_ms: int | None


def find_gaps(times: Sequence[int], step: int) -> list[tuple[int, int, int]]:
    """Lubang pada deret waktu urut: (awal lubang, candle berikutnya, jumlah candle hilang)."""
    found: list[tuple[int, int, int]] = []
    for before, after in pairwise(times):
        if after - before > step:
            found.append((before + step, after, (after - before) // step - 1))
    return found


def _folders(parent: Path) -> list[Path]:
    try:
        with os.scandir(parent) as listing:
            return sorted(
                Path(e.path)
                for e in listing
                if e.is_dir(follow_symlinks=False) and e.name[0] != "."
            )
    except OSError:
        return []


def _files(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as listing:
            return sorted(
                Path(e.path)
                for e in listing
                if e.is_file(follow_symlinks=False)
                and e.name.endswith(".parquet")
                and not e.name.startswith(".")
            )
    except OSError:
        return []


def _empty(source: str, symbol: str, timeframe: str) -> SeriesCoverage:
    return SeriesCoverage(source, symbol, timeframe, None, None, 0, 0, 0, 0, 0, 0, None)


def _series(source: str, symbol: str, timeframe: str, files: list[Path]) -> SeriesCoverage:
    step = step_ms(timeframe)
    good = {Path(p) for p in readable_paths([str(f) for f in files])}
    files = [f for f in files if f in good]
    if not files:
        return _empty(source, symbol, timeframe)
    stats = [f.stat() for f in files]
    conn = connect()
    try:
        row = conn.execute(_GAPS, [[str(f) for f in files], step, step, step]).fetchone()
    except duckdb.Error as exc:
        raise DataIntegrityError(f"parquet unreadable ({type(exc).__name__})") from None
    finally:
        conn.close()
    if row is None or not row[0]:
        return _empty(source, symbol, timeframe)
    count, first, last, gaps, missing = (int(v) for v in row)
    return SeriesCoverage(
        source, symbol, timeframe, first, last, count, (last - first) // step + 1, missing, gaps,
        len(files), sum(s.st_size for s in stats), max(s.st_mtime_ns for s in stats) // 1_000_000,
    )  # fmt: skip


def scan_coverage(
    root: Path, *, configured: Iterable[tuple[str, str, str]] = ()
) -> list[SeriesCoverage]:
    """Semua seri di pohon `root` + seri `configured` yang belum punya data (baris kosong)."""
    found: dict[tuple[str, str, str], SeriesCoverage] = {}
    for source_dir in _folders(root):
        for symbol_dir in _folders(source_dir):
            symbol = from_fs_symbol(symbol_dir.name)
            for tf_dir in _folders(symbol_dir):
                files = _files(tf_dir)
                if symbol is None or not files:
                    continue
                try:
                    key = (check_source(source_dir.name), symbol, check_timeframe(tf_dir.name))
                except DataHubError:
                    continue
                found[key] = _series(*key, files)
    for key in configured:
        found.setdefault(key, _empty(*key))
    return [found[k] for k in sorted(found)]


def series_files(root: Path, source: str, symbol: str, timeframe: str) -> list[Path]:
    return _files(root / check_source(source) / fs_symbol(symbol) / check_timeframe(timeframe))
