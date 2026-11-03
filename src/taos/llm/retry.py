"""Retry dengan backoff eksponensial + jitter untuk error LLM sementara (FR-LLM-05)."""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from taos.llm.types import TransientLlmError

_log = logging.getLogger("taos.llm")


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter: float = 0.25  # fraksi tambahan acak dari delay, agar klien tidak serempak
    max_retry_after: float = 60.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")

    def delay(self, attempt: int, error: TransientLlmError, rng: Callable[[], float]) -> float:
        if error.retry_after is not None:
            return min(error.retry_after, self.max_retry_after)
        backoff = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
        return backoff * (1 + self.jitter * rng())


def with_retry[T](
    call: Callable[[], T],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
) -> T:
    """Panggil `call`; ulangi hanya untuk `TransientLlmError`, maksimal `policy.max_attempts`."""
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return call()
        except TransientLlmError as error:
            if attempt == policy.max_attempts:
                raise
            delay = policy.delay(attempt, error, rng)
            _log.warning(
                "LLM call failed (attempt %d/%d): %s; retrying in %.1fs",
                attempt,
                policy.max_attempts,
                error,
                delay,
            )
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover
