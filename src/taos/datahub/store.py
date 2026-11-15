"""Penyimpanan hub: `<root>/<source>/<SYMBOL>/<timeframe>/YYYY-MM.parquet`.

Penulisan: baris divalidasi di Python, ditulis ke CSV sementara, lalu DuckDB `COPY ... TO parquet`
(ZSTD, satu thread, urut waktu: byte identik untuk isi yang sama) ke berkas `.tmp` di folder yang
sama, di-fsync, dan di-rename (atomik). Pembaca tidak pernah melihat berkas setengah jadi.
Harga `DECIMAL(18,8)`, volume `DECIMAL(38,8)`, waktu `TIMESTAMP` UTC: tanpa float di mana pun.

Bulan "tersegel" (`taos_seal` di metadata parquet) = bulan tertutup yang sudah diambil lengkap dari
arsip resmi; celah di dalamnya adalah celah bursa dan tidak dicoba ulang tiap run.
"""

import contextlib
import logging
import os
import secrets
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import duckdb

from taos.datahub.errors import DataHubError, DataIntegrityError
from taos.datahub.names import (
    Month,
    check_source,
    check_timeframe,
    from_ms,
    fs_symbol,
    months_between,
    step_ms,
)
from taos.datahub.perms import ensure_dir, finalize_file
from taos.datahub.rows import Row, check_row, check_series

_log = logging.getLogger("taos.datahub")
SEAL_KEY = "taos_seal"
TMP_MARK = ".tmp-"
_THREADS = "SET threads=1"
_SELECT_ROWS = (
    "SELECT CAST(epoch_ms(open_time) AS BIGINT) AS ms, open, high, low, close, volume"
    " FROM read_parquet(?) WHERE ms >= ? AND ms < ? ORDER BY ms"
)
_SELECT_STATS = (
    "SELECT filename, count(*), min(CAST(epoch_ms(open_time) AS BIGINT)),"
    " max(CAST(epoch_ms(open_time) AS BIGINT))"
    " FROM read_parquet(?, filename=true) GROUP BY filename"
)
_COPY = (
    "COPY (SELECT epoch_ms(open_ms) AS open_time, open, high, low, close, volume FROM read_csv(?,"
    " header=false, columns={'open_ms': 'BIGINT', 'open': 'DECIMAL(18,8)', 'high': 'DECIMAL(18,8)',"
    " 'low': 'DECIMAL(18,8)', 'close': 'DECIMAL(18,8)', 'volume': 'DECIMAL(38,8)'})"
    " ORDER BY open_ms) TO '@TARGET@' (FORMAT PARQUET, COMPRESSION ZSTD@META@)"
)  # target = jalur buatan sendiri (divalidasi `_quoted`); nilai lewat parameter


@dataclass(frozen=True)
class MonthInfo:
    month: Month
    count: int
    first_ms: int
    last_ms: int
    seal: str | None


DEFAULT_MEMORY_LIMIT = "512MB"
READER_MEMORY_LIMIT = "256MB"  # dashboard/RPC: tak pernah memuat seri utuh
_LOCKDOWN = (
    "SET autoinstall_known_extensions=false",
    "SET autoload_known_extensions=false",
    "SET allow_community_extensions=false",
    "SET lock_configuration=true",  # terakhir: setelan tidak bisa diubah lagi oleh SQL apa pun
)


def connect(memory_limit: str = DEFAULT_MEMORY_LIMIT) -> duckdb.DuckDBPyConnection:
    """DuckDB di memori, satu thread, batas memori, tanpa ekstensi: baca/tulis parquet saja.

    Konfigurasi dikunci (`lock_configuration`): query atas data tak tepercaya tidak bisa memasang
    atau memuat ekstensi, atau melonggarkan batas."""
    conn = duckdb.connect(":memory:")
    conn.execute(_THREADS)
    conn.execute(f"SET memory_limit='{_checked_memory(memory_limit)}'")
    for statement in _LOCKDOWN:
        conn.execute(statement)
    return conn


def _checked_memory(value: str) -> str:
    if not value.endswith("MB") or not value[:-2].isdigit():
        raise DataHubError("memory limit must look like 256MB")
    return value


def month_of(path: Path) -> Month | None:
    if not path.name.endswith(".parquet") or path.name.startswith("."):
        return None
    try:
        return Month.parse(path.name.removesuffix(".parquet"))
    except DataHubError:
        return None


def _quoted(path: Path) -> str:
    text = str(path)
    if "'" in text or "\x00" in text:
        raise DataHubError("hub path contains a character that is not allowed")
    return text


class HubStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def series_dir(self, source: str, symbol: str, timeframe: str) -> Path:
        return self.root / check_source(source) / fs_symbol(symbol) / check_timeframe(timeframe)

    def month_path(self, source: str, symbol: str, timeframe: str, month: Month) -> Path:
        return self.series_dir(source, symbol, timeframe) / f"{month.key}.parquet"

    # --- tulis -----------------------------------------------------------------------------

    def write_month(  # noqa: PLR0913 - satu bulan: seri (3), bulan, baris, segel
        self,
        source: str,
        symbol: str,
        timeframe: str,
        month: Month,
        rows: Sequence[Row],
        *,
        seal: str | None,
    ) -> Path:
        """Tulis (ganti) berkas bulan itu secara atomik. Pemanggil memegang `writer_lock`."""
        step = step_ms(timeframe)
        if not rows:
            raise DataIntegrityError("no candles to write")
        check_series(rows, step, month.span())
        for row in rows:
            check_row(row)
        series = self.series_dir(source, symbol, timeframe)
        final = series / f"{month.key}.parquet"
        ensure_dir(series)
        tmp = series / f".{final.name}{TMP_MARK}{os.getpid()}-{secrets.token_hex(4)}"
        try:
            self._copy(tmp, rows, seal)
            finalize_file(tmp)
            _fsync(tmp)
            os.replace(tmp, final)
            _fsync_dir(series)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise
        return final

    def _copy(self, target: Path, rows: Sequence[Row], seal: str | None) -> None:
        meta = f", KV_METADATA {{{SEAL_KEY}: '{_safe_seal(seal)}'}}" if seal else ""
        statement = _COPY.replace("@TARGET@", _quoted(target)).replace("@META@", meta)
        with tempfile.TemporaryDirectory(prefix="taos-hub-") as scratch:
            source = Path(scratch) / "rows.csv"
            with source.open("w", encoding="ascii", newline="") as handle:
                for r in rows:
                    handle.write(
                        f"{r.open_ms},{r.open:f},{r.high:f},{r.low:f},{r.close:f},{r.volume:f}\n"
                    )
            conn = connect()
            try:
                conn.execute(statement, [str(source)])
            except duckdb.Error as exc:
                raise DataIntegrityError(f"parquet write failed ({type(exc).__name__})") from None
            finally:
                conn.close()

    def clean_stale_temps(self, *, max_age_s: int = 3600) -> int:
        """Hapus sisa `.tmp-` dari penulis yang mati; yang masih baru dibiarkan."""
        removed = 0
        cutoff = time.time() - max_age_s
        for path in self._walk_files():
            if TMP_MARK in path.name and path.name.startswith("."):
                with contextlib.suppress(OSError):
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
        return removed

    def _walk_files(self) -> list[Path]:
        found: list[Path] = []
        stack = [self.root]
        while stack:
            try:
                with os.scandir(stack.pop()) as listing:
                    for entry in listing:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        else:
                            found.append(Path(entry.path))
            except OSError:
                continue
        return found

    # --- baca ------------------------------------------------------------------------------

    def month_files(self, source: str, symbol: str, timeframe: str) -> list[Month]:
        """Bulan yang punya berkas (menurut nama saja, tanpa membuka parquet), urut."""
        series = self.series_dir(source, symbol, timeframe)
        return sorted(m for p in _parquet_files(series) if (m := month_of(p)) is not None)

    def month_infos(self, source: str, symbol: str, timeframe: str) -> dict[Month, MonthInfo]:
        series = self.series_dir(source, symbol, timeframe)
        files = {m: p for p in _parquet_files(series) if (m := month_of(p)) is not None}
        if not files:
            return {}
        paths = readable_paths([str(p) for p in files.values()])
        if not paths:
            return {}
        conn = connect()
        try:
            stats = {
                Path(str(r[0])).name: (int(r[1]), int(r[2]), int(r[3]))
                for r in conn.execute(_SELECT_STATS, [paths]).fetchall()
            }
            seals = {
                Path(str(r[0])).name: _text(r[2])
                for r in conn.execute(
                    "SELECT file_name, key, value FROM parquet_kv_metadata(?)", [paths]
                ).fetchall()
                if _text(r[1]) == SEAL_KEY
            }
        except duckdb.Error as exc:
            raise DataIntegrityError(f"parquet unreadable ({type(exc).__name__})") from None
        finally:
            conn.close()
        return {
            m: MonthInfo(m, *stats[p.name], seals.get(p.name))
            for m, p in files.items()
            if p.name in stats
        }

    def read_rows(
        self, source: str, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Row]:
        """Baris dengan `start <= open < end`, urut dan TERVALIDASI (urutan, duplikat, OHLC)."""
        series = self.series_dir(source, symbol, timeframe)
        first, last = Month.of(from_ms(max(start_ms, 0))), Month.of(from_ms(max(end_ms - 1, 0)))
        paths = [
            str(p)
            for m in months_between(first, last)
            if (p := series / f"{m.key}.parquet").is_file() and not p.is_symlink()
        ]
        if not paths:
            return []
        conn = connect()
        try:
            raw = conn.execute(_SELECT_ROWS, [paths, start_ms, end_ms]).fetchall()
        except duckdb.Error as exc:
            raise DataIntegrityError(f"parquet unreadable ({type(exc).__name__})") from None
        finally:
            conn.close()
        rows = [Row(int(r[0]), r[1], r[2], r[3], r[4], r[5]) for r in raw]
        check_series(rows, step_ms(timeframe))
        for row in rows:
            check_row(row)
        return rows

    def read_month_rows(self, source: str, symbol: str, timeframe: str, month: Month) -> list[Row]:
        start, end = month.span()
        return self.read_rows(source, symbol, timeframe, start, end)


def readable_paths(paths: list[str], memory_limit: str = DEFAULT_MEMORY_LIMIT) -> list[str]:
    """Berkas yang bisa dibuka DuckDB. Berkas rusak dilewati (tidak membunuh seluruh seri): sinkron
    berikutnya menulis ulang bulan itu, `status --verify` melaporkannya."""
    conn = connect(memory_limit)
    try:
        try:
            conn.execute("SELECT count(*) FROM read_parquet(?)", [paths]).fetchone()
        except duckdb.Error:
            return [p for p in paths if _opens(conn, p)]
        return paths
    finally:
        conn.close()


def _opens(conn: duckdb.DuckDBPyConnection, path: str) -> bool:
    try:
        conn.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()
    except duckdb.Error:
        _log.warning("data hub: skipping unreadable parquet file %s", Path(path).name)
        return False
    return True


def _text(value: object) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _safe_seal(seal: str) -> str:
    if not seal.isalnum():
        raise DataHubError("seal must be alphanumeric")
    return seal


def _parquet_files(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as listing:
            return [
                Path(e.path)
                for e in listing
                if e.is_file(follow_symlinks=False) and not e.name.startswith(".")
            ]
    except OSError:
        return []


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):
        _fsync(path)
