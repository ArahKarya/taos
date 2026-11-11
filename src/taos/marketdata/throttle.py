"""Pembatas laju sisi klien + retry untuk API publik gratis (Jupiter, RPC EVM publik)."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from taos.llm.retry import RetryPolicy
from taos.marketdata.source import MarketDataError


@dataclass
class RateLimiter:
    """Jendela geser: paling banyak `calls` permintaan per `window` detik (monotonic)."""

    calls: int
    window: float
    monotonic: Callable[[], float]
    sleep: Callable[[float], None]
    _sent: deque[float] = field(default_factory=deque[float])

    def acquire(self) -> None:
        now = self.monotonic()
        while self._sent and self._sent[0] <= now - self.window:
            self._sent.popleft()
        if len(self._sent) >= self.calls:
            wait = self._sent[0] + self.window - now
            self.sleep(wait)
            now += wait
            self._sent.popleft()
        self._sent.append(now)


def with_retry[T](call: Callable[[], T], retry: RetryPolicy, sleep: Callable[[float], None]) -> T:
    """Ulangi `call` saat `MarketDataError` transient (429/5xx/jaringan), backoff eksponensial."""
    last: MarketDataError | None = None
    for attempt in range(1, retry.max_attempts + 1):
        try:
            return call()
        except MarketDataError as error:
            if not error.transient or attempt == retry.max_attempts:
                raise
            last = error
            sleep(min(retry.max_delay, retry.base_delay * 2 ** (attempt - 1)))
    raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover
