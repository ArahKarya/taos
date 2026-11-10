"""FR-SCH-01: jadwal durasi, cron 5-field, atau sekali, dengan zona waktu eksplisit (#71)."""

from datetime import UTC, datetime, timedelta

import pytest

from taos.scheduler.schedule import MAX_CATCH_UP, Schedule, ScheduleError, catch_up_window


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_duration_slots_are_aligned_and_strictly_after() -> None:
    every = Schedule.parse("15m")

    assert every.next_after(_utc(2026, 11, 10, 9, 7)) == _utc(2026, 11, 10, 9, 15)
    assert every.next_after(_utc(2026, 11, 10, 9, 15)) == _utc(2026, 11, 10, 9, 30)
    assert every.period(_utc(2026, 11, 10, 9, 15)) == timedelta(minutes=15)


def test_cron_uses_the_explicit_timezone() -> None:
    """07:00 WIB = 00:00 UTC."""
    daily = Schedule.parse("0 7 * * *", timezone="Asia/Jakarta")

    assert daily.next_after(_utc(2026, 11, 10, 3, 0)) == _utc(2026, 11, 11, 0, 0)
    assert daily.period(_utc(2026, 11, 11, 0, 0)) == timedelta(days=1)


def test_weekly_cron() -> None:
    monday = Schedule.parse("0 8 * * 1", timezone="Asia/Jakarta")

    # 10 Nov 2026 = Selasa; Senin berikutnya 16 Nov 08:00 WIB = 01:00 UTC.
    assert monday.next_after(_utc(2026, 11, 10, 0, 0)) == _utc(2026, 11, 16, 1, 0)


def test_once_runs_a_single_time() -> None:
    once = Schedule.parse("2026-11-12T09:30:00+07:00")

    assert once.next_after(_utc(2026, 11, 10)) == _utc(2026, 11, 12, 2, 30)
    assert once.next_after(_utc(2026, 11, 12, 2, 30)) is None


@pytest.mark.parametrize(
    "text", ["", "15x", "0m", "30s", "* * *", "61 * * * *", "2026-11-12T09:30:00", "1h30m"]
)
def test_invalid_schedules_are_rejected(text: str) -> None:
    with pytest.raises(ScheduleError):
        Schedule.parse(text)


def test_unknown_timezone_is_rejected() -> None:
    with pytest.raises(ScheduleError, match="timezone"):
        Schedule.parse("5m", timezone="Mars/Olympus")


def test_catch_up_is_half_a_period_capped_at_two_hours() -> None:
    slot = _utc(2026, 11, 10, 9, 0)

    assert catch_up_window(Schedule.parse("30m"), slot) == timedelta(minutes=15)
    assert catch_up_window(Schedule.parse("4h"), slot) == MAX_CATCH_UP
    assert catch_up_window(Schedule.parse("2026-11-10T16:00:00+07:00"), slot) == MAX_CATCH_UP
