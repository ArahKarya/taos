"""Interrupt yang bisa dipicu dari thread lain (FR-CORE-04), mis. `/kill` atau Ctrl-C."""

import threading


class InterruptFlag:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._reason = ""
        self._lock = threading.Lock()

    def set(self, reason: str = "interrupted") -> None:
        with self._lock:
            self._reason = reason
        self._event.set()

    def clear(self) -> None:
        with self._lock:
            self._reason = ""
        self._event.clear()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float) -> bool:
        return self._event.wait(timeout)

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason
