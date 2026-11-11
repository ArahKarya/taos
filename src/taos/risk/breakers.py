"""Pemutus sirkuit yang mengaktifkan kill switch otomatis (PRD 8.3 butir 2 dan 3).

Keduanya murni (tanpa I/O). `events()`/`streak()` dan argumen konstruktor yang sama dipakai OMS
untuk menyimpan dan memulihkan hitungannya melewati restart (NFR-02, `oms/risk_state.py`).
"""

from collections import deque
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta

POLICY_REJECTIONS = 10
POLICY_WINDOW = timedelta(minutes=10)
VENUE_ERRORS = 5


class PolicyRejectionBreaker:
    """>= 10 penolakan kategori policy dalam 10 menit: indikasi halusinasi atau prompt injection."""

    def __init__(
        self,
        threshold: int = POLICY_REJECTIONS,
        window: timedelta = POLICY_WINDOW,
        *,
        events: Iterable[datetime] = (),
    ) -> None:
        self._threshold = threshold
        self._window = window
        self._events: deque[datetime] = deque(sorted(events))

    @property
    def window(self) -> timedelta:
        return self._window

    def record(self, at: datetime) -> bool:
        """Catat satu penolakan policy; True jika ambang tercapai."""
        self._events.append(at)
        while self._events and at - self._events[0] > self._window:
            self._events.popleft()
        return len(self._events) >= self._threshold

    def events(self) -> tuple[datetime, ...]:
        return tuple(self._events)


class VenueErrorBreaker:
    """>= 5 error kritis beruntun dari satu venue: kunci venue itu saja."""

    def __init__(
        self, threshold: int = VENUE_ERRORS, *, streaks: Mapping[str, int] | None = None
    ) -> None:
        self._threshold = threshold
        self._streaks: dict[str, int] = dict(streaks or {})

    def record_error(self, venue: str) -> bool:
        self._streaks[venue] = self._streaks.get(venue, 0) + 1
        return self._streaks[venue] >= self._threshold

    def record_success(self, venue: str) -> None:
        self._streaks[venue] = 0

    def streak(self, venue: str) -> int:
        return self._streaks.get(venue, 0)
