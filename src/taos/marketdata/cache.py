"""Cache candle di DuckDB (`market.duckdb`), satu proses penulis (B18).

Harga dan volume disimpan sebagai `DECIMAL(38,18)` sehingga kembali sebagai `Decimal`;
waktu sebagai milidetik epoch UTC agar tidak bergantung pada zona waktu DuckDB.
"""

import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from taos.domain.types import Candle
from taos.marketdata.source import timeframe_delta

_SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    venue     VARCHAR NOT NULL,
    symbol    VARCHAR NOT NULL,
    timeframe VARCHAR NOT NULL,
    open_ms   BIGINT NOT NULL,
    open      DECIMAL(38, 18) NOT NULL,
    high      DECIMAL(38, 18) NOT NULL,
    low       DECIMAL(38, 18) NOT NULL,
    close     DECIMAL(38, 18) NOT NULL,
    volume    DECIMAL(38, 18) NOT NULL,
    PRIMARY KEY (venue, symbol, timeframe, open_ms)
)
"""
_COLUMNS = "venue, symbol, timeframe, open_ms, open, high, low, close, volume"
# Query dirakit sekali dari konstanta kolom di atas; nilai selalu lewat parameter.
_INSERT = f"INSERT OR REPLACE INTO candles ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"  # noqa: S608
_SELECT_RANGE = (
    f"SELECT {_COLUMNS} FROM candles WHERE venue = ? AND symbol = ? AND timeframe = ?"  # noqa: S608
    " AND open_ms >= ? AND open_ms < ? ORDER BY open_ms"
)
_SELECT_SERIES = (
    f"SELECT {_COLUMNS} FROM candles WHERE venue = $venue AND symbol = $symbol"  # noqa: S608
    " AND timeframe = $timeframe ORDER BY open_ms"
)
_IMPORT = f"INSERT OR REPLACE INTO candles ({_COLUMNS}) SELECT {_COLUMNS} FROM read_parquet(?)"  # noqa: S608


def _ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


class MarketCache:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._conn = connection
        # Koneksi DuckDB tidak aman dipakai bersamaan dari beberapa thread.
        self._lock = threading.Lock()

    @classmethod
    def open(cls, path: Path, *, read_only: bool = False) -> "MarketCache":
        connection = duckdb.connect(str(path), read_only=read_only)
        if not read_only:
            connection.execute(_SCHEMA)
        return cls(connection)

    @classmethod
    def in_memory(cls) -> "MarketCache":
        """Cache sementara (mis. saat `market.duckdb` dipegang proses lain)."""
        connection = duckdb.connect(":memory:")
        connection.execute(_SCHEMA)
        return cls(connection)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert(self, candles: Iterable[Candle]) -> int:
        """Simpan candle yang sudah tutup; candle yang masih berjalan tidak di-cache."""
        rows = [
            (c.venue, c.symbol, c.timeframe, _ms(c.open_time), c.open, c.high, c.low, c.close,
             c.volume)
            for c in candles
            if c.closed
        ]  # fmt: skip
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(_INSERT, rows)
        return len(rows)

    def candles(  # noqa: PLR0913 - rentang query + batas tunggu lock
        self,
        venue: str,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        lock_timeout_s: float | None = None,
    ) -> list[Candle]:
        """Candle dengan `start <= open_time < end`, urut waktu. `lock_timeout_s`: pembaca yang
        tidak boleh menunggu penulis (RPC dashboard) gagal cepat dengan `TimeoutError`."""
        timeout = -1 if lock_timeout_s is None else lock_timeout_s
        if not self._lock.acquire(timeout=timeout):
            raise TimeoutError("candle cache is busy")
        try:
            rows = self._conn.execute(
                _SELECT_RANGE, [venue, symbol, timeframe, _ms(start), _ms(end)]
            ).fetchall()
        finally:
            self._lock.release()
        return [Candle(r[0], r[1], r[2], _dt(r[3]), r[4], r[5], r[6], r[7], r[8]) for r in rows]

    def missing_ranges(
        self, venue: str, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime]]:
        """Rentang `[mulai, akhir)` yang belum ada, agar data historis tidak diminta ulang."""
        step = _ms(datetime.fromtimestamp(0, tz=UTC) + timeframe_delta(timeframe))
        with self._lock:
            present = {
                int(row[0])
                for row in self._conn.execute(
                    "SELECT open_ms FROM candles WHERE venue = ? AND symbol = ? AND timeframe = ?"
                    " AND open_ms >= ? AND open_ms < ?",
                    [venue, symbol, timeframe, _ms(start), _ms(end)],
                ).fetchall()
            }
        gaps: list[tuple[datetime, datetime]] = []
        gap_start: int | None = None
        for ms in range(_ms(start), _ms(end), step):
            if ms not in present and gap_start is None:
                gap_start = ms
            elif ms in present and gap_start is not None:
                gaps.append((_dt(gap_start), _dt(ms)))
                gap_start = None
        if gap_start is not None:
            gaps.append((_dt(gap_start), end))
        return gaps

    def export_parquet(self, path: Path, venue: str, symbol: str, timeframe: str) -> None:
        with self._lock:
            relation = self._conn.sql(
                _SELECT_SERIES, params={"venue": venue, "symbol": symbol, "timeframe": timeframe}
            )
            relation.write_parquet(str(path))

    def import_parquet(self, path: Path) -> int:
        with self._lock:
            before = self._count()
            self._conn.execute(_IMPORT, [str(path)])
            return self._count() - before

    def _count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM candles").fetchone()
        return int(row[0]) if row else 0
