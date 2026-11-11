"""Retry untuk API quote DEX publik gratis (Jupiter, RPC EVM publik).

Hanya jalur yang boleh menunggu (feed) yang di-retry; jalur order (di bawah `oms.lock`) memanggil
dengan `attempts=1` sehingga tidak pernah tidur (review #132 H1).
"""

from collections.abc import Callable

from taos.llm.retry import RetryPolicy
from taos.marketdata.source import MarketDataError


def with_retry[T](
    call: Callable[[], T],
    retry: RetryPolicy,
    sleep: Callable[[float], None],
    *,
    attempts: int | None = None,
) -> T:
    """Ulangi `call` saat `MarketDataError` transient (429/5xx/jaringan), backoff eksponensial."""
    limit = retry.max_attempts if attempts is None else attempts
    last: MarketDataError | None = None
    for attempt in range(1, limit + 1):
        try:
            return call()
        except MarketDataError as error:
            if not error.transient or attempt == limit:
                raise
            last = error
            sleep(min(retry.max_delay, retry.base_delay * 2 ** (attempt - 1)))
    raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover
