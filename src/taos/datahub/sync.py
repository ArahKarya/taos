"""Sinkronisasi satu seri (simbol x timeframe) ke hub: arsip dulu, REST untuk sisa. Resumable.

Per bulan, dari bulan pertama bursa sampai bulan ini (urut lama -> baru, jadi berhenti kapan pun =
awalan utuh):
- tersegel atau sudah lengkap -> dilewati (tanpa jaringan);
- bulan tertutup -> arsip BULANAN (checksum + validasi). Sukses = bulan TERSEGEL (celah di dalamnya
  adalah celah bursa, tidak dicoba lagi). Gagal/404 -> jatuh ke tahap berikut;
- sisanya: arsip HARIAN untuk hari utuh yang kosong (bila kosongnya > 2 hari), lalu REST untuk
  celah yang tersisa. Bulan tertutup yang arsip bulanannya tak ada baru disegel (`rest`) setelah
  3 hari lewat akhir bulan, memberi arsip bulanan waktu terbit.
Hanya candle TERTUTUP yang pernah ditulis. Penulisan atomik per bulan (`HubStore.write_month`).
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from taos.datahub.archive import parse_klines
from taos.datahub.coverage import find_gaps
from taos.datahub.errors import (
    ArchiveError,
    ArchiveNotFoundError,
    BanError,
    ChecksumError,
    DataIntegrityError,
)
from taos.datahub.fetch import ArchiveFetcher
from taos.datahub.names import (
    SOURCE_BINANCE,
    Month,
    floor_ms,
    from_ms,
    months_between,
    step_ms,
    to_ms,
)
from taos.datahub.restfill import RestSource, fetch_range
from taos.datahub.rows import Row
from taos.datahub.store import HubStore, MonthInfo
from taos.marketdata.source import MarketDataError, RateLimitedError

_log = logging.getLogger("taos.datahub")
DAY_MS = 86_400_000
DAILY_MIN_MISSING_MS = 2 * DAY_MS  # kosong <= 2 hari: REST lebih murah daripada unduhan harian
SEAL_AFTER = timedelta(days=3)
RECENT_CANDLES = 10  # ekor bulan berjalan yang SELALU diambil ulang dan menimpa yang tersimpan
SAFETY_MS = 2000  # candle dianggap tertutup hanya bila close + 2 dtk <= jam SERVER
SKEW_WARN_MS = 5000

type Status = Literal["ok", "stopped", "error"]


@dataclass(frozen=True)
class Event:
    """Kemajuan: hanya kode dan angka (aman untuk cincin aktivitas)."""

    kind: Literal["month", "series"]
    symbol: str
    timeframe: str
    month: str | None
    status: str  # archive | daily | rest | skipped | ok | stopped | error
    rows: int
    error: str | None = None


@dataclass(frozen=True)
class SyncResult:
    symbol: str
    timeframe: str
    status: Status
    error: str | None
    months_written: int
    rows_written: int


@dataclass(frozen=True)
class _Frame:
    """Rentang yang seharusnya ada untuk satu bulan: [lo, hi) pada grid, hanya yang tertutup."""

    month: Month
    lo: int
    hi: int
    step: int
    whole_month_closed: bool


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _no_pace() -> None:
    return None


def _error_code(error: Exception) -> str:
    if isinstance(error, ChecksumError):
        return "checksum"
    if isinstance(error, ArchiveNotFoundError):
        return "not_found"
    if isinstance(error, DataIntegrityError):
        return "integrity"
    return "archive"


class Syncer:
    def __init__(  # noqa: PLR0913 - injeksi: sumber, jam, tempo, kemajuan
        self,
        store: HubStore,
        archives: ArchiveFetcher,
        rest: RestSource,
        *,
        clock: Callable[[], datetime] = _utcnow,
        pace: Callable[[], None] = _no_pace,
        monotonic: Callable[[], float] = time.monotonic,
        progress: Callable[[Event], None] | None = None,
        source: str = SOURCE_BINANCE,
    ) -> None:
        self._store, self._archives, self._rest = store, archives, rest
        self._clock, self._pace, self._mono = clock, pace, monotonic
        self._progress = progress
        self._source = source

    def _emit(self, event: Event) -> None:
        if self._progress is not None:
            self._progress(event)

    # --- seri ------------------------------------------------------------------------------

    def sync(
        self,
        symbol: str,
        timeframe: str,
        *,
        since: datetime | None = None,
        budget_s: float | None = None,
    ) -> SyncResult:
        deadline = None if budget_s is None else self._mono() + budget_s
        written = [0, 0, 0]  # bulan, baris, bulan gagal
        status: Status = "ok"
        error: str | None = None
        try:
            status = self._run(symbol, timeframe, since, deadline, written)
            if written[2]:  # bulan beracun dilewati dan dilaporkan; sisanya tetap diproses
                status, error = "error", "integrity"
        except BanError:
            raise
        except RateLimitedError as exc:
            raise BanError(str(exc), retry_after_s=exc.retry_after_s, status=exc.status) from None
        except MarketDataError:
            status, error = "error", "rest_unavailable"
        except DataIntegrityError:
            status, error = "error", "integrity"
        except _NoDataError:
            status, error = "error", "no_data"
        result = SyncResult(symbol, timeframe, status, error, written[0], written[1])
        self._emit(Event("series", symbol, timeframe, None, status, written[1], error))
        return result

    def _first_open(self, symbol: str, timeframe: str, infos: dict[Month, MonthInfo]) -> int:
        step = step_ms(timeframe)
        try:
            self._pace()
            probe = self._rest.candles(symbol, timeframe, since=from_ms(0), limit=1)
        except RateLimitedError:
            raise
        except MarketDataError:
            if not infos:
                raise
            return min(i.first_ms for i in infos.values())
        if not probe:
            raise _NoDataError
        return floor_ms(to_ms(probe[0].open_time), step)

    def _server_now_ms(self) -> int:
        """Jam SERVER Binance (bukan jam Pi, yang tak punya RTC) dikurangi margin keamanan."""
        local = to_ms(self._clock())
        getter = getattr(self._rest, "server_time", None)
        if not callable(getter):
            return local - SAFETY_MS
        self._pace()
        server = to_ms(cast("datetime", getter()))
        if abs(server - local) > SKEW_WARN_MS:
            _log.warning(
                "data hub: local clock differs from the exchange by %d s", (server - local) // 1000
            )
        return server - SAFETY_MS

    def _run(
        self, symbol: str, timeframe: str, since: datetime | None, deadline: float | None,
        written: list[int],
    ) -> Status:  # fmt: skip
        step, now_ms = step_ms(timeframe), self._server_now_ms()
        infos = self._store.month_infos(self._source, symbol, timeframe)
        first = self._first_open(symbol, timeframe, infos)
        start = max(first, floor_ms(to_ms(since), step)) if since is not None else first
        limit_ms = floor_ms(now_ms, step)  # candle dengan open < limit_ms sudah tertutup
        if limit_ms <= start:
            return "ok"
        for month in months_between(Month.of(from_ms(start)), Month.of(from_ms(limit_ms - 1))):
            if deadline is not None and self._mono() >= deadline:
                return "stopped"
            m_lo, m_hi = month.span()
            frame = _Frame(month, max(m_lo, start), min(m_hi, limit_ms), step, m_hi <= limit_ms)
            try:
                wrote = self._month(symbol, timeframe, frame, infos.get(month), now_ms)
            except BanError:
                raise
            except (DataIntegrityError, ArchiveError) as exc:
                self._emit(
                    Event("month", symbol, timeframe, month.key, "failed", 0, _error_code(exc))
                )
                written[2] += 1
                continue
            written[0] += wrote > 0
            written[1] += wrote
        return "ok"

    # --- bulan -----------------------------------------------------------------------------

    def _month(
        self, symbol: str, timeframe: str, frame: _Frame, info: MonthInfo | None, now_ms: int
    ) -> int:
        """Baris baru yang ditulis untuk bulan ini (0 = dilewati atau tak ada yang baru)."""
        # Bulan berjalan tidak pernah dilewati karena "lengkap": ekornya diambil ulang tiap run.
        done = info is not None and (
            info.seal is not None or (frame.whole_month_closed and _complete(info, frame))
        )
        if done:
            self._emit(Event("month", symbol, timeframe, frame.month.key, "skipped", 0))
            return 0
        before = (
            self._store.read_month_rows(self._source, symbol, timeframe, frame.month)
            if info
            else []
        )
        merged = {r.open_ms: r for r in before}
        recent = self._drop_recent(merged, frame)
        status, error, seal = "rest", None, None
        sealed = frame.whole_month_closed and self._try_monthly(symbol, timeframe, frame, merged)
        if sealed is True:
            status, seal = "archive", "archive"
        else:
            if isinstance(sealed, str):
                error = sealed
            used_daily = self._daily(symbol, timeframe, frame, merged, now_ms)
            status = "daily" if used_daily else "rest"
        rest_error: MarketDataError | None = None
        if seal is None:
            rest_error = self._rest_holes(symbol, timeframe, frame, merged)
            if frame.whole_month_closed and rest_error is None and self._old_enough(frame, now_ms):
                seal = "rest"
        if rest_error is not None:  # REST gagal: ekor lama lebih baik daripada ekor kosong
            merged.update((k, v) for k, v in recent.items() if k not in merged)
        rows = sorted(merged.values(), key=lambda r: r.open_ms)
        added = len(rows) - len(before)
        if rows and (rows != before or (seal and (info is None or info.seal != seal))):
            self._store.write_month(self._source, symbol, timeframe, frame.month, rows, seal=seal)
        self._emit(Event("month", symbol, timeframe, frame.month.key, status, max(added, 0), error))
        if rest_error is not None:
            raise rest_error
        return max(added, 0)

    @staticmethod
    def _drop_recent(merged: dict[int, Row], frame: _Frame) -> dict[int, Row]:
        """Bulan berjalan: buang `RECENT_CANDLES` terakhir agar diambil ulang (menimpa)."""
        if frame.whole_month_closed:
            return {}
        cut = frame.hi - RECENT_CANDLES * frame.step
        dropped = {k: v for k, v in merged.items() if k >= cut}
        for key in dropped:
            del merged[key]
        return dropped

    def _old_enough(self, frame: _Frame, now_ms: int) -> bool:
        return now_ms >= to_ms(frame.month.end + SEAL_AFTER)

    def _try_monthly(
        self, symbol: str, timeframe: str, frame: _Frame, merged: dict[int, Row]
    ) -> bool | str:
        """True = arsip bulanan terpakai; selain itu kode kegagalan (str) untuk laporan."""
        try:
            csv = self._archives.fetch_csv(symbol, timeframe, frame.month.key, daily=False)
            rows = parse_klines(csv, timeframe, frame.month.span())
        except BanError:
            raise
        except (ArchiveError, DataIntegrityError) as exc:
            return _error_code(exc)
        merged.update((r.open_ms, r) for r in rows if frame.lo <= r.open_ms < frame.hi)
        return True

    def _daily(
        self, symbol: str, timeframe: str, frame: _Frame, merged: dict[int, Row], now_ms: int
    ) -> bool:
        """Arsip harian untuk hari UTC utuh yang kosong; True bila ada yang terpakai."""
        missing = self._first_missing(frame, merged)
        today = floor_ms(now_ms, DAY_MS)
        if missing is None or frame.hi - missing <= DAILY_MIN_MISSING_MS:
            return False
        used = False
        for day in range(floor_ms(missing, DAY_MS), min(frame.hi, today), DAY_MS):
            if (
                day < frame.lo
                or day + DAY_MS > frame.hi
                or any(day <= t < day + DAY_MS for t in merged)
            ):
                continue
            used = self._one_day(symbol, timeframe, day, merged) or used
        return used

    def _one_day(self, symbol: str, timeframe: str, day: int, merged: dict[int, Row]) -> bool:
        period = from_ms(day).strftime("%Y-%m-%d")
        try:
            csv = self._archives.fetch_csv(symbol, timeframe, period, daily=True)
            rows = parse_klines(csv, timeframe, (day, day + DAY_MS))
        except BanError:
            raise
        except (ArchiveError, DataIntegrityError):
            return False
        merged.update((r.open_ms, r) for r in rows)
        return True

    def _first_missing(self, frame: _Frame, merged: dict[int, Row]) -> int | None:
        times = sorted(merged)
        if not times or times[0] > frame.lo:
            return frame.lo
        holes = find_gaps(times, frame.step)
        if holes:
            return holes[0][0]
        return times[-1] + frame.step if times[-1] + frame.step < frame.hi else None

    def _rest_holes(
        self, symbol: str, timeframe: str, frame: _Frame, merged: dict[int, Row]
    ) -> MarketDataError | None:
        """REST untuk kepala, lubang dalam, dan ekor rentang; kegagalan dikembalikan (data sebagian
        tetap ditulis oleh pemanggil)."""
        times = sorted(merged)
        spans: list[tuple[int, int]] = []
        if not times:
            spans.append((frame.lo, frame.hi))
        else:
            if times[0] > frame.lo:
                spans.append((frame.lo, times[0]))
            spans.extend((a, b) for a, b, _n in find_gaps(times, frame.step))
            if times[-1] + frame.step < frame.hi:
                spans.append((times[-1] + frame.step, frame.hi))
        try:
            for window in spans:
                rows = fetch_range(
                    self._rest, self._pace, symbol, timeframe, window=window, step=frame.step
                )
                merged.update((r.open_ms, r) for r in rows)
        except MarketDataError as exc:  # termasuk RateLimitedError: ditulis sebagian, lalu naik
            return exc
        return None


def _complete(info: MonthInfo, frame: _Frame) -> bool:
    """Bulan ini sudah memuat setiap candle tertutup yang seharusnya ada, tanpa lubang."""
    expected = (frame.hi - frame.lo) // frame.step
    return (
        info.first_ms == frame.lo
        and info.last_ms == frame.hi - frame.step
        and info.count == expected
    )


class _NoDataError(Exception):
    """Bursa tidak punya candle untuk seri ini."""
