"""Cron sederhana untuk `schedule` strategi: `menit jam hari bulan hari-minggu` (UTC).

Didukung per kolom: `*`, `*/n`, `a`, `a-b`, `a-b/n`, dan daftar `a,b`. Hari-minggu 0-6 (0 = Minggu,
7 juga Minggu). Jika hari-bulan dan hari-minggu sama-sama dibatasi, cukup salah satu cocok (cron).
"""

from dataclasses import dataclass
from datetime import datetime

_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_FIELDS = 5


class CronError(ValueError):
    """Ekspresi cron tidak valid."""


@dataclass(frozen=True)
class Cron:
    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    days_restricted: bool
    weekdays_restricted: bool

    @classmethod
    def parse(cls, expression: str) -> "Cron":
        parts = expression.split()
        if len(parts) != _FIELDS:
            raise CronError(f"cron needs 5 fields, got {len(parts)}: {expression!r}")
        sets = [_field(part, low, high) for part, (low, high) in zip(parts, _BOUNDS, strict=True)]
        weekdays = frozenset(0 if d == 7 else d for d in sets[4])  # 7 = Minggu
        return cls(expression, sets[0], sets[1], sets[2], sets[3], weekdays,
                   parts[2] != "*", parts[4] != "*")  # fmt: skip

    def matches(self, when: datetime) -> bool:
        if when.minute not in self.minutes or when.hour not in self.hours:
            return False
        if when.month not in self.months:
            return False
        day_ok = when.day in self.days
        weekday_ok = (when.isoweekday() % 7) in self.weekdays
        if self.days_restricted and self.weekdays_restricted:
            return day_ok or weekday_ok
        return day_ok and weekday_ok


def _field(text: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for item in text.split(","):
        values.update(_item(item, low, high))
    return frozenset(values)


def _item(item: str, low: int, high: int) -> range:
    span, _, step_text = item.partition("/")
    step = _number(step_text, 1, high) if step_text else 1
    if span == "*":
        start, end = low, high
    elif "-" in span:
        first, last = span.split("-", 1)
        start, end = _number(first, low, high), _number(last, low, high)
        if start > end:
            raise CronError(f"range {span!r} runs backwards")
    else:
        start = _number(span, low, high)
        end = high if step_text else start
    return range(start, end + 1, step)


def _number(text: str, low: int, high: int) -> int:
    if not text.isdigit():
        raise CronError(f"{text!r} is not a number")
    value = int(text)
    if not low <= value <= high:
        raise CronError(f"{value} is outside {low}-{high}")
    return value
