"""Dead-man switch (F6L-3, B40, FR-VEN-07): heartbeat scheduleCancel yang tidak pernah crash."""

import logging
import threading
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


# --- review B15 #124 -----------------------------------------------------------------------


def test_shutdown_cancels_resting_entries_before_clearing() -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)
    seen: list[int] = []

    def cancel_entries() -> bool:
        seen.append(len(venue.calls))
        return True

    loop.guard(cancel_entries)
    loop.tick()
    loop.stop()

    assert seen == [1]  # sesudah heartbeat, sebelum clear
    assert venue.calls[-1] is None


def test_shutdown_keeps_the_schedule_armed_when_entries_cannot_be_cancelled(
    caplog: pytest.LogCaptureFixture,
) -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)
    loop.guard(lambda: False)
    loop.tick()

    with caplog.at_level(logging.WARNING, logger="taos.deadman"):
        loop.stop()

    assert None not in venue.calls  # jadwal tetap terpasang: venue yang membatalkan entry
    assert loop.armed_until is not None
    assert "left armed" in caplog.text


def test_shutdown_keeps_the_schedule_when_the_entry_cancel_raises() -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)

    def boom() -> bool:
        raise RuntimeError("db closed")

    loop.guard(boom)
    loop.tick()
    loop.stop()

    assert None not in venue.calls


def test_no_heartbeat_after_stop() -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)
    loop.tick()
    loop.stop()
    calls = len(venue.calls)

    assert loop.beat() is False  # thread yang terlambat tidak memasang ulang jadwal
    assert len(venue.calls) == calls


def test_a_beat_in_flight_during_stop_is_cleared_afterwards() -> None:
    venue, clock = Venue(), Clock()
    loop = _loop(venue, clock)
    entered, release = threading.Event(), threading.Event()
    original = venue.schedule_cancel

    def slow(deadline: datetime | None) -> None:
        if deadline is not None:
            entered.set()
            release.wait()
        original(deadline)

    venue.schedule_cancel = slow  # type: ignore[method-assign]
    worker = threading.Thread(target=loop.beat)
    worker.start()
    entered.wait()
    stopper = threading.Thread(target=loop.stop, kwargs={"timeout_s": 0})
    stopper.start()
    release.set()
    worker.join()
    stopper.join()

    assert venue.calls[-1] is None  # clear selalu sesudah heartbeat yang sedang berjalan


def test_clear_is_attempted_after_an_ambiguous_beat() -> None:
    venue, clock = Venue(), Clock()
    venue.fail = [VenueError("timed out", transient=True)]  # mungkin tetap diterima venue
    loop = _loop(venue, clock)
    loop.tick()
    assert loop.armed_until is None

    loop.stop()

    assert venue.calls[-1] is None


# --- notifikasi Telegram (#126) ----------------------------------------------------------


def _noisy(venue: Venue, clock: Clock) -> tuple[DeadManLoop, list[str]]:
    sent: list[str] = []
    loop = DeadManLoop(venue, interval_s=60, deadline_s=180, clock=clock, notify=sent.append)
    return loop, sent


def test_operator_is_told_once_per_failure_episode_and_on_recovery() -> None:
    venue, clock = Venue(), Clock()
    loop, sent = _noisy(venue, clock)
    loop.tick()
    venue.fail = [VenueError("down", transient=True) for _ in range(5)]

    for _ in range(5):  # gagal 5x: peringatan pada kegagalan ke-3, lalu satu soal tenggat lewat
        clock.advance(60)
        loop.tick()
    clock.advance(60)
    loop.tick()  # pulih

    assert len(sent) == 3
    assert "3 kali" in sent[0]
    assert "hl" in sent[0]
    assert "stop" in sent[1].lower()
    assert "pulih" in sent[2].lower()


def test_a_single_blip_does_not_notify() -> None:
    venue, clock = Venue(), Clock()
    loop, sent = _noisy(venue, clock)
    venue.fail = [VenueError("blip", transient=True)]

    loop.tick()
    clock.advance(60)
    loop.tick()

    assert sent == []


def test_a_failing_notifier_never_breaks_the_heartbeat() -> None:
    venue, clock = Venue(), Clock()

    def broken(_text: str) -> None:
        raise OSError("state.db locked")

    loop = DeadManLoop(venue, interval_s=60, deadline_s=180, clock=clock, notify=broken)
    venue.fail = [VenueError("down", transient=True) for _ in range(3)]
    for _ in range(4):
        loop.tick()
        clock.advance(60)

    assert loop.armed_until is not None  # heartbeat ke-4 tetap berhasil


def test_notices_never_carry_exception_text() -> None:
    """Pesan error venue bisa memuat detail mentah; notifikasi hanya menyebut jenisnya."""
    venue, clock = Venue(), Clock()
    loop, sent = _noisy(venue, clock)
    venue.fail = [VenueError("secret-ish detail 0xdeadbeef", transient=True) for _ in range(3)]
    for _ in range(3):
        loop.tick()
        clock.advance(60)

    assert sent
    assert all("0xdeadbeef" not in text for text in sent)
