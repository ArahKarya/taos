"""Anggaran iterasi per giliran (FR-CORE-03). Thread-safe agar bisa dibagi dengan sub-agent."""

import threading


class IterationBudget:
    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("iteration budget must be >= 1")
        self._limit = limit
        self._used = 0
        self._lock = threading.Lock()

    def try_consume(self) -> bool:
        with self._lock:
            if self._used >= self._limit:
                return False
            self._used += 1
            return True

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return self._limit - self._used
