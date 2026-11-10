"""Jadwal job (FR-SCH-01): durasi (`15m`), cron 5-field, atau sekali (ISO dengan offset).

Cron dievaluasi di zona waktu job (default `Asia/Jakarta`), slot durasi diselaraskan ke epoch
UTC supaya slot yang sama selalu bernilai sama setelah restart (kunci ledger anti-ganda).
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from taos.skills.schedule import Cron, CronError

DEFAULT_TIMEZONE = "Asia/Jakarta"
MAX_CATCH_UP = timedelta(hours=2)  # FR-SCH-05
_DURATION = re.compile(r"^([1-9][0-9]*)([mhd])$")
_UNITS = {"m": 60, "h": 3600, "d": 86400}
_MINUTE = timedelta(minutes=1)
_SEARCH_LIMIT = timedelta(days=400)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

Kind = Literal["every", "cron", "once"]


class ScheduleError(ValueError):
    """Teks jadwal atau zona waktu tidak valid."""


@dataclass(frozen=True)
class Schedule:
    kind: Kind
    text: str
    timezone: str
    every: timedelta | None = None
    cron: Cron | None = None
    at: datetime | None = None

    @classmethod
    def parse(cls, text: str, *, timezone: str = DEFAULT_TIMEZONE) -> "Schedule":
        text = text.strip()
        _zone(timezone)
        duration = _DURATION.match(text)
        if duration:
            seconds = int(duration.group(1)) * _UNITS[duration.group(2)]
            return cls("every", text, timezone, every=timedelta(seconds=seconds))
        if len(text.split()) == 5:
            try:
                return cls("cron", text, timezone, cron=Cron.parse(text))
            except CronError as exc:
                raise ScheduleError(str(exc)) from None
        return cls("once", text, timezone, at=_instant(text))

    def next_after(self, when: datetime) -> datetime | None:
        """Slot pertama yang lebih besar dari `when` (UTC), atau None bila tidak ada lagi."""
        if self.every is not None:
            steps = (when - _EPOCH) // self.every + 1
            return _EPOCH + self.every * steps
        if self.cron is not None:
            return self._next_cron(self.cron, when)
        if self.at is None:
            return None
        return self.at if self.at > when else None

    def period(self, slot: datetime) -> timedelta | None:
        """Jarak ke slot berikutnya (untuk jendela catch-up); None untuk jadwal sekali."""
        if self.every is not None:
            return self.every
        following = self.next_after(slot)
        return None if following is None or self.kind == "once" else following - slot

    def _next_cron(self, cron: Cron, when: datetime) -> datetime | None:
        zone = _zone(self.timezone)
        candidate = when.astimezone(UTC).replace(second=0, microsecond=0) + _MINUTE
        limit = candidate + _SEARCH_LIMIT
        while candidate < limit:
            if cron.matches(candidate.astimezone(zone)):
                return candidate
            candidate += _MINUTE
        return None


def catch_up_window(schedule: Schedule, slot: datetime) -> timedelta:
    """FR-SCH-05: setengah periode, maksimal 2 jam (jadwal sekali: 2 jam)."""
    period = schedule.period(slot)
    if period is None:
        return MAX_CATCH_UP
    return min(period / 2, MAX_CATCH_UP)


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ScheduleError(f"unknown timezone {name!r}") from None


def _instant(text: str) -> datetime:
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise ScheduleError(
            f"schedule {text!r} is not a duration (15m), 5-field cron, or ISO time"
        ) from None
    if value.tzinfo is None:
        raise ScheduleError(f"one-off time {text!r} needs an explicit offset, e.g. +07:00")
    return value.astimezone(UTC)
