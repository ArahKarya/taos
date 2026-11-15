"""Riwayat backtest dari hub bila hub MENUTUPI rentang yang diminta; selain itu tidak dipakai.

Menutupi = candle pertama hub <= awal (sejajar grid) dan candle terakhir hub tidak lebih dari
`TOLERATED_LAG` tertinggal dari batas yang diminta (job menyegarkan tiap 15 menit; toleransi =
dua run terlewat). Lubang asli bursa di tengah diterima (sumber API pun punya lubang yang sama)
tetapi dihitung dan dilaporkan di catatan hasil. File rusak/tak terbaca = tidak menutupi:
backtest jatuh ke jalur lama, tidak gagal.

Bukan jalur trading: hanya membaca parquet lokal; tidak pernah ke jaringan.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from taos.datahub.coverage import find_gaps
from taos.datahub.errors import DataHubError
from taos.datahub.names import Month, from_ms, step_ms, to_ms
from taos.datahub.rows import Row
from taos.datahub.store import HubStore, MonthInfo
from taos.domain.types import Candle

_log = logging.getLogger("taos.datahub")
TOLERATED_LAG_MS = 30 * 60 * 1000
SEALED_GAP_TOLERANCE_PCT = 1  # celah bursa sah: <= 1% candle (min. 5 candle); lubang hub: nol
SEALED_GAP_MIN_ALLOWANCE = 5


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _candle(source: str, symbol: str, timeframe: str, row: Row) -> Candle:
    return Candle(source, symbol, timeframe, from_ms(row.open_ms), row.open, row.high, row.low,
                  row.close, row.volume, closed=True)  # fmt: skip


class HubHistory:
    """Dipakai `load_history`; mencatat seri yang dilayani untuk catatan hasil backtest."""

    def __init__(self, store: HubStore, *, clock: Callable[[], datetime] = _utcnow) -> None:
        self._store = store
        self._clock = clock
        self._used: dict[tuple[str, str], int] = {}

    def slice(
        self, venue: str, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...] | None:
        try:
            return self._slice(venue, symbol, timeframe, start, end)
        except DataHubError as exc:  # nama tak valid, parquet rusak: jatuh ke jalur lama
            _log.warning("data hub unusable for %s %s (%s)", symbol, timeframe, type(exc).__name__)
            return None

    def _slice(
        self, venue: str, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...] | None:
        step = step_ms(timeframe)
        infos = self._store.month_infos(venue, symbol, timeframe)
        if not infos:
            return None
        first = min(i.first_ms for i in infos.values())
        last = max(i.last_ms for i in infos.values())
        now_ms = to_ms(self._clock())
        need_to = min(to_ms(end), now_ms - now_ms % step)  # batas atas yang bisa sudah tertutup
        need_from = to_ms(start) - to_ms(start) % step
        if first > need_from or last + step < need_to - TOLERATED_LAG_MS:
            return None
        rows = self._store.read_rows(venue, symbol, timeframe, to_ms(start), need_to)
        if not rows:
            return None
        sealed = self._exchange_gaps(rows, step, infos)
        if sealed is None:
            return None  # lubang hub (bulan tak tersegel/hilang/rusak) atau terlalu banyak celah
        self._used[(symbol, timeframe)] = self._used.get((symbol, timeframe), 0) + sealed
        return tuple(_candle(venue, symbol, timeframe, r) for r in rows)

    @staticmethod
    def _exchange_gaps(rows: list[Row], step: int, infos: dict[Month, MonthInfo]) -> int | None:
        """Jumlah candle hilang yang berasal dari celah BURSA (di dalam bulan tersegel), atau None
        bila ada lubang hub: celah di bulan tak tersegel, melintasi bulan, atau bulan yang tak
        terbaca. Celah bursa sah dibatasi `SEALED_GAP_TOLERANCE_PCT` dari jumlah candle."""
        sealed = 0
        for first, nxt, missing in find_gaps([r.open_ms for r in rows], step):
            month = Month.of(from_ms(first))
            info = infos.get(month)
            inside = month == Month.of(from_ms(nxt - step))
            if info is None or info.seal is None or not inside:
                return None
            sealed += missing
        allowed = max(
            SEALED_GAP_MIN_ALLOWANCE, (len(rows) + sealed) * SEALED_GAP_TOLERANCE_PCT // 100
        )
        if sealed > allowed:
            return None
        return sealed

    def note(self) -> str | None:
        if not self._used:
            return None
        series = ", ".join(f"{s} {tf}" for s, tf in sorted(self._used))
        missing = sum(self._used.values())
        tail = (
            f"; {missing} missing candle(s) in sealed exchange gaps (accepted)" if missing else ""
        )
        return f"data source: local Data Hub, real market history ({series}){tail}"
