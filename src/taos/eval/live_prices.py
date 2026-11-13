"""Harga untuk signifikansi live (Q1 §3, B64): candle TERTUTUP dari cache profil, tanpa jaringan.

`market.duckdb` hanya punya satu penulis (daemon, B18), jadi sumbernya berlapis:
1. DuckDB hanya-baca: berhasil bila daemon tidak berjalan;
2. di dalam proses daemon sendiri (`ui.promotion` mengevaluasi promosi): DuckDB menolak koneksi
   hanya-baca ke berkas yang sudah dibuka tulis di proses yang sama, maka dipakai koneksi biasa
   ke instance yang sama dan hanya SELECT;
3. proses lain saat daemon berjalan: RPC `candles` daemon (juga hanya membaca cache), dipaging
   mundur lewat parameter `end`.
Tidak ada lapis yang meminta data ke bursa; candle yang tidak ada berarti trade dikecualikan.
"""

from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol, cast

import duckdb

from taos.config.profile import ProfilePaths
from taos.marketdata.source import timeframe_delta

__all__ = [
    "CandleSource",
    "Candles",
    "DuckCandles",
    "Fetch",
    "FirstAvailable",
    "PricesUnavailable",
    "RpcCandles",
    "daemon_fetch",
    "profile_candles",
]

PAGE = 1000  # = batas `limit` RPC candles
MAX_PAGES = (
    30  # 30 000 candle: 180 hari 15m muat; timeframe lebih kecil terpotong (trade dikecualikan)
)
RPC_TIMEOUT_S = 5
_SELECT = (
    "SELECT venue, open_ms, close FROM candles WHERE symbol = ? AND timeframe = ?"
    " AND open_ms >= ? AND open_ms <= ? ORDER BY venue, open_ms"
)

type Candles = list[tuple[datetime, Decimal]]
type Fetch = Callable[[dict[str, object]], Mapping[str, Any]]


class PricesUnavailable(Exception):  # noqa: N818 - nama domain, bukan kegagalan program
    """Candle tidak bisa dibaca sekarang; pesannya aman ditampilkan."""


class CandleSource(Protocol):
    def __call__(
        self, symbol: str, timeframe: str, start: datetime, end: datetime, /
    ) -> Sequence[tuple[datetime, Decimal]]:
        """Close candle yang dibuka di `[start, end)` dan sudah tutup pada `end`, urut naik."""
        ...


def _ms(value: datetime) -> int:
    return int(value.timestamp()) * 1000 + value.microsecond // 1000


class DuckCandles:
    """`market.duckdb` dibaca langsung; koneksi dibuka saat pertama dipakai."""

    def __init__(self, path: Path, *, same_process_writer: bool = True) -> None:
        self._path = path
        self._shared = same_process_writer
        self._conn: duckdb.DuckDBPyConnection | None = None

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _connect(self) -> duckdb.DuckDBPyConnection:
        if self._conn is not None:
            return self._conn
        if not self._path.is_file():
            raise PricesUnavailable("no market cache yet (market.duckdb)")
        try:
            self._conn = duckdb.connect(str(self._path), read_only=True)
        except duckdb.ConnectionException:
            if not self._shared:
                raise PricesUnavailable("market cache is open for writing") from None
            self._conn = duckdb.connect(str(self._path))  # instance milik proses ini: hanya SELECT
        except duckdb.IOException as exc:
            if "lock" in str(exc).lower():
                raise PricesUnavailable("market cache is locked by the running daemon") from None
            raise PricesUnavailable("market cache is not readable (IOException)") from None
        except duckdb.Error as exc:
            raise PricesUnavailable(
                f"market cache is not readable ({type(exc).__name__})"
            ) from None
        return self._conn

    def __call__(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> Candles:
        last_open = end - timeframe_delta(timeframe)
        try:
            rows = (
                self._connect()
                .execute(_SELECT, [symbol, timeframe, _ms(start), _ms(last_open)])
                .fetchall()
            )
        except duckdb.Error as exc:
            raise PricesUnavailable(
                f"market cache is not readable ({type(exc).__name__})"
            ) from None
        return _one_venue(rows)


def _one_venue(rows: Sequence[tuple[Any, ...]]) -> Candles:
    """Cache per profil biasanya satu venue sumber; bila lebih, yang candlenya terbanyak."""
    by_venue: dict[str, Candles] = {}
    for venue, open_ms, close in rows:
        at = datetime.fromtimestamp(int(open_ms) // 1000, tz=UTC)
        by_venue.setdefault(str(venue), []).append((at, Decimal(close)))
    if not by_venue:
        return []
    best = max(sorted(by_venue), key=lambda v: len(by_venue[v]))
    return by_venue[best]


class RpcCandles:
    """RPC `candles` daemon (hanya cache), dipaging mundur sampai `start` atau MAX_PAGES."""

    def __init__(self, fetch: Fetch, *, max_pages: int = MAX_PAGES) -> None:
        self._fetch = fetch
        self._max_pages = max_pages

    def __call__(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> Candles:
        found: dict[datetime, Decimal] = {}
        cursor = end
        for _ in range(self._max_pages):
            params: dict[str, object] = {
                "symbol": symbol, "timeframe": timeframe, "limit": PAGE, "end": cursor.isoformat(),
            }  # fmt: skip
            page = _page(self._fetch(params))
            found.update(page)
            if len(page) < PAGE or min(at for at, _ in page) <= start:
                break
            cursor = min(at for at, _ in page)
        return sorted((at, close) for at, close in found.items() if start <= at < end)


def _page(result: Mapping[str, Any]) -> Candles:
    raw = result.get("candles")
    if not isinstance(raw, list):
        raise PricesUnavailable("daemon sent an unreadable candle list")
    rows: Candles = []
    for item in cast("list[Any]", raw):
        if not isinstance(item, dict):
            raise PricesUnavailable("daemon sent an unreadable candle")
        candle = cast("dict[str, Any]", item)
        try:
            at = datetime.fromisoformat(str(candle.get("open_time")).replace("Z", "+00:00"))
            close = Decimal(str(candle.get("close")))
        except (ValueError, InvalidOperation):
            raise PricesUnavailable("daemon sent an unreadable candle") from None
        if at.tzinfo is None or not close.is_finite():
            raise PricesUnavailable("daemon sent an unreadable candle")
        rows.append((at.astimezone(UTC), close))
    return rows


class FirstAvailable:
    """Sumber pertama yang bisa dibaca; semuanya gagal = alasan tiap sumber."""

    def __init__(self, sources: Sequence[CandleSource]) -> None:
        self._sources = tuple(sources)

    def __call__(self, symbol: str, timeframe: str, start: datetime, end: datetime) -> Candles:
        reasons: list[str] = []
        for source in self._sources:
            try:
                return list(source(symbol, timeframe, start, end))
            except PricesUnavailable as exc:
                reasons.append(str(exc))
        raise PricesUnavailable("; ".join(reasons) or "no price source")


def daemon_fetch(paths: ProfilePaths) -> Fetch:
    """RPC `candles` lewat socket CLI profil (user yang sama dengan daemon)."""
    # Impor di sini: modul eval tidak menarik lapisan RPC kecuali sumber ini benar-benar dipakai.
    from taos.rpc.client import DaemonUnavailableError, RemoteError, call  # noqa: PLC0415
    from taos.rpc.server import socket_path  # noqa: PLC0415

    def fetch(params: dict[str, object]) -> Mapping[str, Any]:
        try:
            return call(socket_path(paths), "candles", params, timeout_s=RPC_TIMEOUT_S)
        except (DaemonUnavailableError, RemoteError) as exc:
            raise PricesUnavailable(f"daemon candles unavailable: {exc}") from None

    return fetch


@contextmanager
def profile_candles(paths: ProfilePaths) -> Generator[CandleSource]:
    """Sumber candle CLI/daemon: DuckDB langsung, lalu RPC daemon bila cache terkunci."""
    duck = DuckCandles(paths.market_db)
    try:
        yield FirstAvailable((duck, RpcCandles(daemon_fetch(paths))))
    finally:
        duck.close()
