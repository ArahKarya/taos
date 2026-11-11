"""Dead-man switch (F6L-3, B40, FR-VEN-07): heartbeat scheduleCancel yang tidak pernah crash."""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from taos.config.schema import VenueConfig
from taos.deadman import DeadManLoop, dead_man_for
from taos.venues.base import VenueCapabilities, VenueError

T0 = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


class Venue:
    name = "hl"

    def __init__(self, *, cancel_on_disconnect: bool = True) -> None:
        self.calls: list[datetime | None] = []
        self.fail: list[Exception] = []
        self._cod = cancel_on_disconnect

    def capabilities(self) -> VenueCapabilities:
        return VenueCapabilities(native_stop=True, cancel_on_disconnect=self._cod, perp=True)

    def schedule_cancel(self, deadline: datetime | None) -> None:
        self.calls.append(deadline)
        if self.fail:
            raise self.fail.pop(0)


class NoSchedule:
    name = "binance"

    def capabilities(self) -> VenueCapabilities:
        return VenueCapabilities(native_stop=True, cancel_on_disconnect=True)

    def balances(self) -> Mapping[str, Any]:
        return {}


def _loop(venue: Venue, clock: Clock, interval: int = 60, deadline: int = 180) -> DeadManLoop:
    return DeadManLoop(venue, interval_s=interval, deadline_s=deadline, clock=clock)


def test_heartbeat_renews_the_deadline_every_interval() -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)

    assert loop.tick() is True  # langsung dipasang saat start
    clock.advance(30)
    assert loop.tick() is None  # belum waktunya
    clock.advance(30)
    assert loop.tick() is True

    assert venue.calls == [T0 + timedelta(seconds=180), T0 + timedelta(seconds=240)]
    assert all(d is not None and d > T0 for d in venue.calls)


def test_heartbeat_failure_is_a_warning_and_the_next_interval_retries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    venue, clock = Venue(), Clock()
    venue.fail = [VenueError("hyperliquid RequestTimeout: timed out", transient=True)]
    loop = _loop(venue, clock)

    with caplog.at_level(logging.WARNING, logger="taos.deadman"):
        assert loop.tick() is False
        clock.advance(60)
        assert loop.tick() is True

    assert len(venue.calls) == 2
    assert "dead-man heartbeat failed" in caplog.text
    assert loop.armed_until == clock.now + timedelta(seconds=180)


def test_unexpected_errors_never_escape_the_heartbeat() -> None:
    venue, clock = Venue(), Clock()
    venue.fail = [RuntimeError("boom"), ValueError("deadline must be at least 5 s")]
    loop = _loop(venue, clock)

    assert loop.tick() is False
    clock.advance(60)
    assert loop.tick() is False


def test_a_lapsed_deadline_is_reported_once_as_an_error(caplog: pytest.LogCaptureFixture) -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)
    loop.tick()
    venue.fail = [VenueError("down", transient=True) for _ in range(5)]

    with caplog.at_level(logging.WARNING, logger="taos.deadman"):
        for _ in range(5):
            clock.advance(60)
            loop.tick()

    lapsed = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(lapsed) == 1
    assert "protective stops" in lapsed[0].getMessage()


def test_clean_stop_clears_the_schedule_so_stops_survive_a_deliberate_shutdown() -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)
    loop.tick()

    loop.stop()

    assert venue.calls[-1] is None
    assert loop.armed_until is None


def test_stop_without_a_heartbeat_sends_nothing() -> None:
    venue = Venue()
    _loop(venue, Clock()).stop()
    assert venue.calls == []


def test_failed_clear_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)
    loop.tick()
    venue.fail = [VenueError("down", transient=True)]

    with caplog.at_level(logging.WARNING, logger="taos.deadman"):
        loop.stop()

    assert "will cancel all open orders" in caplog.text


def test_loop_is_only_built_for_venues_that_cancel_on_disconnect() -> None:
    config = VenueConfig(type="ccxt", exchange="hyperliquid", market="perp", testnet=True,
                         dead_man_interval_s=30, dead_man_deadline_s=90)  # fmt: skip

    built = dead_man_for(Venue(), config)
    assert built is not None
    assert (built.interval_s, built.deadline_s) == (30, 90)
    assert dead_man_for(Venue(cancel_on_disconnect=False), config) is None
    assert dead_man_for(NoSchedule(), config) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(("interval", "deadline"), [(60, 60), (0, 180), (1, 4)])
def test_loop_refuses_unsafe_timing(interval: int, deadline: int) -> None:
    with pytest.raises(ValueError, match="dead-man"):
        _loop(Venue(), Clock(), interval, deadline)
