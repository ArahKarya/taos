"""Feed harga terakhir per simbol (polling di thread) dan deteksi data basi (FR-MD-03).

Stop guardian memakai instans feed sendiri (FR-MD-05). `StreamingPriceFeed` (stream_feed.py,
B51) memperluas feed ini dengan WebSocket; REST di sini tetap jalur cadangannya. `StaticFeed`
dipakai test, termasuk untuk mensimulasikan feed yang macet.
"""

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol

from taos.domain.types import PriceQuote
from taos.marketdata.source import MarketDataError

_log = logging.getLogger("taos.marketdata")


class QuoteSource(Protocol):
    def quote(self, symbol: str) -> PriceQuote: ...


class QuoteFeed(Protocol):
    def latest(self, symbol: str) -> PriceQuote | None: ...

    def is_stale(self, symbol: str, max_age: timedelta) -> bool: ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


class _Latest:
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._quotes: dict[str, PriceQuote] = {}

    def latest(self, symbol: str) -> PriceQuote | None:
        with self._lock:
            return self._quotes.get(symbol)

    def set(self, quote: PriceQuote) -> None:
        with self._lock:
            self._quotes[quote.symbol] = quote

    def quotes(self) -> tuple[PriceQuote, ...]:
        """Salinan quote terakhir semua simbol (urut simbol), untuk status operator/dashboard."""
        with self._lock:
            return tuple(self._quotes[s] for s in sorted(self._quotes))

    def is_stale(self, symbol: str, max_age: timedelta) -> bool:
        quote = self.latest(symbol)
        # Tidak ada data sama dengan basi: risk check gagal tertutup.
        return quote is None or quote.age(self._clock()) > max_age


class StaticFeed(_Latest):
    def __init__(
        self, quotes: Mapping[str, PriceQuote], *, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        super().__init__(clock)
        for quote in quotes.values():
            self.set(quote)


class PriceFeed(_Latest):
    def __init__(
        self,
        source: QuoteSource,
        symbols: Iterable[str],
        *,
        poll_interval_s: float = 2.0,
        stale_alert_after: timedelta = timedelta(seconds=120),
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        super().__init__(clock)
        self._source = source
        self._symbols = tuple(dict.fromkeys(symbols))
        self._interval = poll_interval_s
        self._alert_after = stale_alert_after
        self._alerted: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def poll_interval_s(self) -> float:
        return self._interval

    def poll_once(self) -> None:
        for symbol in self._due_symbols():
            try:
                self.set(self._source.quote(symbol))
            except MarketDataError as exc:
                _log.warning("quote for %s failed: %s", symbol, exc)
        self._check_alerts()

    def transport(self) -> str:
        """Jalur data aktif untuk status operator; feed ini selalu polling REST."""
        return "rest"

    def _due_symbols(self) -> tuple[str, ...]:
        # Subclass stream (B51) hanya mem-poll simbol yang stream-nya tidak segar.
        return self._symbols

    def stale_symbols(self) -> tuple[str, ...]:
        return tuple(s for s in self._symbols if self.is_stale(s, self._alert_after))

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-price-feed", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self._interval)

    def _check_alerts(self) -> None:
        stale = set(self.stale_symbols())
        for symbol in sorted(stale - self._alerted):
            _log.warning("price feed for %s has been stale for > %s", symbol, self._alert_after)
        self._alerted = stale
