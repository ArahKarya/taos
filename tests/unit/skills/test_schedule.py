from datetime import UTC, datetime

import pytest

from taos.skills.schedule import Cron, CronError


def at(day: int, hour: int, minute: int, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)  # 1 Nov 2026 = Minggu


def test_every_four_hours_at_minute_five() -> None:
    cron = Cron.parse("5 */4 * * *")

    assert cron.matches(at(3, 0, 5))
    assert cron.matches(at(3, 20, 5))
    assert not cron.matches(at(3, 1, 5))
    assert not cron.matches(at(3, 4, 6))


def test_lists_ranges_and_steps() -> None:
    cron = Cron.parse("0,30 9-17/2 * * 1-5")

    assert cron.matches(at(2, 9, 30))  # Senin
    assert cron.matches(at(2, 17, 0))
    assert not cron.matches(at(2, 10, 0))
    assert not cron.matches(at(1, 9, 0))  # Minggu


def test_sunday_as_zero_or_seven_and_day_or_weekday() -> None:
    assert Cron.parse("0 0 * * 7").matches(at(1, 0, 0))
    assert Cron.parse("0 0 * * 0").matches(at(1, 0, 0))
    either = Cron.parse("0 0 15 * 1")  # tanggal 15 ATAU Senin
    assert either.matches(at(15, 0, 0))
    assert either.matches(at(2, 0, 0))
    assert not either.matches(at(3, 0, 0))
    assert not Cron.parse("0 0 1 12 *").matches(at(1, 0, 0, month=11))


@pytest.mark.parametrize(
    "expression", ["* * * *", "60 * * * *", "a * * * *", "5-1 * * * *", "*/0 * * * *", "-1 * * * *"]
)
def test_invalid(expression: str) -> None:
    with pytest.raises(CronError):
        Cron.parse(expression)
