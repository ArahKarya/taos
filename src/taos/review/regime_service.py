"""Pembaca regime di daemon: cache per timeframe, single-flight, dan tenggat total.

Pengambilan candle adalah I/O jaringan ke bursa (timeout HTTP puluhan detik per simbol). Tanpa
pagar, `/market_regime` di thread gateway Telegram bisa menunda `/kill` dan `/panic`, dan dashboard
bisa membanjiri bursa. Di sini:

- hasil di-cache `OK_TTL_S` (lengkap) atau `PARTIAL_TTL_S` (ada simbol `no_data`), per
  (timeframe, simbol, sisi): pembaca lain mendapat hasil yang sama tanpa I/O;
- single-flight: satu pengambilan berjalan per kunci, pemanggil lain menunggu hasilnya;
- semua pengambilan lewat SATU thread pekerja (tidak ada tulisan cache candle bersamaan), dan
  pemanggil menunggu paling lama `deadline_s`; yang belum selesai = `no_data` (fail-closed).
  Pekerja yang macet tidak menahan pemanggil, dan pekerjaan antrean yang sudah lewat tenggat
  langsung dilewati.
"""

import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from taos.marketdata.source import TIMEFRAMES
from taos.review.regime_view import MarketReader, read_regimes, regime_payload

DEADLINE_S = 6.0
OK_TTL_S = 30.0
PARTIAL_TTL_S = 10.0
MAX_ENTRIES = 32

type _Key = tuple[str, tuple[str, ...], bool]


class RegimeService:
    def __init__(
        self,
        market: MarketReader,
        *,
        deadline_s: float = DEADLINE_S,
        ok_ttl_s: float = OK_TTL_S,
        partial_ttl_s: float = PARTIAL_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._market = market
        self._deadline = deadline_s
        self._ok_ttl = ok_ttl_s
        self._partial_ttl = partial_ttl_s
        self._clock = clock
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="taos-regime")
        self._guard = threading.Lock()
        self._cache: dict[_Key, tuple[float, dict[str, Any]]] = {}
        self._flights: dict[_Key, threading.Lock] = {}

    def read(
        self, symbols: Sequence[str], timeframe: str, *, short_capable: bool
    ) -> dict[str, Any]:
        if timeframe not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {', '.join(TIMEFRAMES)}")
        key: _Key = (timeframe, tuple(symbols), short_capable)
        hit = self._fresh(key)
        if hit is not None:
            return hit
        flight = self._flight(key)
        if not flight.acquire(timeout=self._deadline + 1):
            return regime_payload([], symbols, timeframe, short_capable=short_capable)
        try:
            hit = self._fresh(key)  # pemanggil sebelumnya baru saja mengisinya
            if hit is not None:
                return hit
            result = self._compute(key)
            self._store(key, result)
            return result
        finally:
            flight.release()

    def _compute(self, key: _Key) -> dict[str, Any]:
        timeframe, symbols, short_capable = key
        rows: list[dict[str, Any]] = []
        started = self._clock()
        future: Future[dict[str, Any]] = self._pool.submit(
            self._work, symbols, timeframe, short_capable, rows, started
        )
        try:
            return future.result(timeout=self._deadline)
        except FutureTimeout:
            return regime_payload(list(rows), symbols, timeframe, short_capable=short_capable)

    def _work(
        self,
        symbols: tuple[str, ...],
        timeframe: str,
        short_capable: bool,
        rows: list[dict[str, Any]],
        submitted: float,
    ) -> dict[str, Any]:
        left = self._deadline - (self._clock() - submitted)  # antrean lama = tenggat sudah lewat
        return read_regimes(
            self._market, symbols, timeframe, short_capable=short_capable,
            deadline_s=max(left, 0.0), clock=self._clock, rows_out=rows,
        )  # fmt: skip

    def _fresh(self, key: _Key) -> dict[str, Any] | None:
        with self._guard:
            found = self._cache.get(key)
        if found is not None and found[0] > self._clock():
            return found[1]
        return None

    def _store(self, key: _Key, result: dict[str, Any]) -> None:
        complete = all(r["error"] is None for r in result["symbols"])
        ttl = self._ok_ttl if complete else self._partial_ttl
        with self._guard:
            if len(self._cache) >= MAX_ENTRIES:
                self._cache.pop(min(self._cache, key=lambda k: self._cache[k][0]))
            self._cache[key] = (self._clock() + ttl, result)

    def _flight(self, key: _Key) -> threading.Lock:
        with self._guard:
            return self._flights.setdefault(key, threading.Lock())
