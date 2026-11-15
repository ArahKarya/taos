"""Ekspor hub ke CSV (`taos data export`) dan verifikasi penuh (`taos data status --verify`).

Dibaca bulan demi bulan: seri 1m bertahun-tahun tidak pernah dimuat utuh ke memori. CSV ditulis ke
berkas sementara lalu di-rename (atomik); tidak menimpa berkas yang sudah ada tanpa `force`.
"""

import contextlib
import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from taos.datahub.coverage import find_gaps
from taos.datahub.errors import DataHubError
from taos.datahub.names import (
    Month,
    from_ms,
    iso_z,
    months_between,
    step_ms,
    to_ms,
)
from taos.datahub.store import HubStore

HEADER = "open_time,open,high,low,close,volume\n"


def export_csv(  # noqa: PLR0913 - satu seri + rentang + tujuan
    store: HubStore,
    source: str,
    symbol: str,
    timeframe: str,
    *,
    start: datetime,
    end: datetime,
    path: Path,
    force: bool = False,
) -> int:
    """Tulis candle `start <= open < end` ke `path`; mengembalikan jumlah baris."""
    if start >= end:
        raise DataHubError("--from must be before --to")
    if path.exists() and not force:
        raise DataHubError("output file already exists (use --force to overwrite)")
    lo, hi = to_ms(start), to_ms(end)
    months = months_between(Month.of(start), Month.of(from_ms(hi - 1)))
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
    count = 0
    try:
        # O_EXCL|O_NOFOLLOW 0600: tidak menimpa/mengikuti berkas atau symlink yang sudah ada.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii", newline="") as handle:
            handle.write(HEADER)
            for month in months:
                m_lo, m_hi = month.span()
                for r in store.read_rows(source, symbol, timeframe, max(lo, m_lo), min(hi, m_hi)):
                    stamp = iso_z(from_ms(r.open_ms))
                    handle.write(
                        f"{stamp},{r.open:f},{r.high:f},{r.low:f},{r.close:f},{r.volume:f}\n"
                    )
                    count += 1
        _publish(tmp, path, force=force)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return count


def _publish(tmp: Path, path: Path, *, force: bool) -> None:
    """Tanpa `force`: `link` gagal bila tujuan sudah ada (atomik, tidak ada jendela cek-lalu-tulis),
    lalu temp dihapus. Dengan `force`: rename menimpa."""
    if force:
        os.replace(tmp, path)
        return
    try:
        os.link(tmp, path)
    except FileExistsError:
        raise DataHubError("output file already exists (use --force to overwrite)") from None
    tmp.unlink()


@dataclass(frozen=True)
class VerifyReport:
    months: int
    candles: int
    gaps: tuple[tuple[int, int, int], ...]  # (awal, berikutnya, jumlah hilang)
    error: str | None


def verify_series(store: HubStore, source: str, symbol: str, timeframe: str) -> VerifyReport:
    """Baca setiap bulan dengan validasi penuh (urutan, duplikat, OHLC) dan kumpulkan celah."""
    step = step_ms(timeframe)
    candles = 0
    gaps: list[tuple[int, int, int]] = []
    last: int | None = None
    months = store.month_files(source, symbol, timeframe)
    try:
        for month in months:
            times = [r.open_ms for r in store.read_month_rows(source, symbol, timeframe, month)]
            if last is not None and times:
                gaps.extend(find_gaps([last, times[0]], step))
            gaps.extend(find_gaps(times, step))
            candles += len(times)
            last = times[-1] if times else last
    except DataHubError as exc:
        return VerifyReport(len(months), candles, tuple(gaps), str(exc))
    return VerifyReport(len(months), candles, tuple(gaps), None)
