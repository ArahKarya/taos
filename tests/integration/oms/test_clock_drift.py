"""PRD 8.3 butir 5: jam sistem bergeser > 5 detik dari jam venue -> kill switch.

Pi tidak punya RTC, jadi jam yang melenceng setelah boot tanpa NTP adalah kasus nyata. Pemicu
hanya dari pengukuran: dua pengukuran beruntun di atas ambang; data yang hilang tidak memicu.
"""

import logging
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.oms.clock_drift import (
    CLOCK_CHECK_INTERVAL_S,
    CLOCK_DRIFT_TRIGGER,
    MAX_CLOCK_DRIFT_S,
    ClockDriftMonitor,
    server_clock_of,
)
from taos.venues.base import VenueError
from taos.venues.binance import BinanceVenue
from taos.venues.shadow import ShadowVenue
from tests.integration.oms.stack import SYMBOL, Stack, make_stack
from tests.integration.venues.fake_binance import FakeBinance

D = Decimal


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


class VenueClock:
    """Jam venue palsu: `offset` detik dari jam lokal; `fail` = fetch gagal."""

    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.offset = 0.0
        self.fail = False
        self.latency = 0.0
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        if self.fail:
            raise VenueError("timeout", transient=True)
        self.stack.clock.advance(self.latency)
        return self.stack.clock() + timedelta(seconds=self.offset)


def _monitor(stack: Stack, venue_clock: VenueClock, **kwargs: int) -> ClockDriftMonitor:
    return ClockDriftMonitor(stack.oms, venue_clock, clock=stack.clock, **kwargs)


def _measure(stack: Stack, monitor: ClockDriftMonitor, venue_clock: VenueClock, *offsets: float):  # type: ignore[no-untyped-def]
    results = []
    for offset in offsets:
        venue_clock.offset = offset
        results.append(monitor.tick())
        stack.clock.advance(CLOCK_CHECK_INTERVAL_S)
    return results


def _kill_rows(stack: Stack) -> list[tuple[str, str, str]]:
    rows = stack.conn.execute(
        "SELECT action, trigger, actor FROM kill_switch_events ORDER BY rowid"
    ).fetchall()
    return [tuple(r) for r in rows]


def test_defaults_match_the_prd() -> None:
    assert MAX_CLOCK_DRIFT_S == 5
    assert CLOCK_CHECK_INTERVAL_S == 60
    assert CLOCK_DRIFT_TRIGGER == "clock_drift"


def test_two_consecutive_drifts_kill(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)

    drifts = _measure(stack, monitor, venue_clock, 6)
    assert stack.killswitch.state().global_mode is None
    drifts += _measure(stack, monitor, venue_clock, 6.5)

    assert drifts == [timedelta(seconds=6), timedelta(seconds=6.5)]
    assert stack.killswitch.state().global_mode == "kill"
    assert _kill_rows(stack) == [("on", CLOCK_DRIFT_TRIGGER, "system")]


def test_local_clock_ahead_of_the_venue_counts_too(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)

    _measure(stack, monitor, venue_clock, -7, -7)

    assert stack.killswitch.state().global_mode == "kill"


def test_drift_at_the_threshold_does_not_kill(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)

    _measure(stack, monitor, venue_clock, 5, -5, 5, 5)

    assert stack.killswitch.state().global_mode is None


def test_good_measurement_breaks_the_streak(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)

    _measure(stack, monitor, venue_clock, 9, 0.2, 9, 0.1, 9)

    assert stack.killswitch.state().global_mode is None


def test_fetch_failures_never_trigger(stack: Stack, caplog: pytest.LogCaptureFixture) -> None:
    venue_clock = VenueClock(stack)
    venue_clock.fail = True
    monitor = _monitor(stack, venue_clock)

    with caplog.at_level(logging.WARNING, logger="taos.oms"):
        drifts = _measure(stack, monitor, venue_clock, 0, 0, 0)

    assert drifts == [None, None, None]
    assert stack.killswitch.state().global_mode is None
    assert "venue clock unavailable" in caplog.text


def test_failures_between_drifts_neither_count_nor_reset(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)

    _measure(stack, monitor, venue_clock, 8)
    venue_clock.fail = True
    _measure(stack, monitor, venue_clock, 8)
    assert stack.killswitch.state().global_mode is None
    venue_clock.fail = False
    _measure(stack, monitor, venue_clock, 8)

    assert stack.killswitch.state().global_mode == "kill"


def test_slow_round_trip_is_not_a_measurement(stack: Stack) -> None:
    """Latensi besar membuat selisihnya tidak bisa dipercaya: tidak dihitung sama sekali."""
    venue_clock = VenueClock(stack)
    venue_clock.latency = 12
    monitor = _monitor(stack, venue_clock)

    drifts = _measure(stack, monitor, venue_clock, 20, 20, 20)

    assert drifts == [None, None, None]
    assert stack.killswitch.state().global_mode is None


def test_latency_is_split_before_comparing(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    venue_clock.latency = 4  # server menjawab di tengah perjalanan: +2 s dari awal request
    monitor = _monitor(stack, venue_clock)

    drifts = _measure(stack, monitor, venue_clock, 0)

    assert drifts == [timedelta(seconds=2)]


def test_checks_only_once_per_interval(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)

    monitor.tick()
    stack.clock.advance(CLOCK_CHECK_INTERVAL_S - 1)
    assert monitor.tick() is None
    stack.clock.advance(1)
    monitor.tick()

    assert venue_clock.calls == 2


def test_operator_resume_needs_two_fresh_measurements(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)
    _measure(stack, monitor, venue_clock, 9, 9, 9, 9)  # tetap melenceng selama kill aktif
    assert len(_kill_rows(stack)) == 1

    stack.killswitch.deactivate(actor="operator:cli")
    _measure(stack, monitor, venue_clock, 9)
    assert stack.killswitch.state().global_mode is None
    _measure(stack, monitor, venue_clock, 9)

    assert stack.killswitch.state().global_mode == "kill"
    assert [r[0] for r in _kill_rows(stack)] == ["on", "off", "on"]


def test_streak_does_not_carry_over_a_kill_from_another_trigger(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)
    _measure(stack, monitor, venue_clock, 9)  # satu pengukuran buruk
    stack.killswitch.activate(mode="kill", trigger="R15", actor="system")
    _measure(stack, monitor, venue_clock, 9)
    stack.killswitch.deactivate(actor="operator:cli")

    _measure(stack, monitor, venue_clock, 9)

    assert stack.killswitch.state().global_mode is None


def test_active_panic_is_not_downgraded(stack: Stack) -> None:
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)

    _measure(stack, monitor, venue_clock, 9, 9, 9)

    assert stack.killswitch.state().global_mode == "panic"
    assert len(_kill_rows(stack)) == 1


def test_threshold_is_configurable(stack: Stack) -> None:
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock, max_drift_s=2)

    _measure(stack, monitor, venue_clock, 3, 3)

    assert stack.killswitch.state().global_mode == "kill"


def test_kill_leaves_exits_working(stack: Stack) -> None:
    assert stack.buy("0.1").accepted
    venue_clock = VenueClock(stack)
    monitor = _monitor(stack, venue_clock)
    _measure(stack, monitor, venue_clock, 9, 9)
    stack.refresh()

    assert stack.buy("0.01").decision.failed_check == "R1"
    closed = stack.oms.close_position("paper", SYMBOL, origin="agent", reason="exit")
    assert closed is not None
    assert closed.accepted, closed.reason


def test_venue_is_asked_under_the_profile_lock(stack: Stack) -> None:
    """Oms.lock: semua akses venue diserialkan; thread lain tidak bisa masuk saat mengukur."""
    seen: list[bool] = []

    def server_time() -> datetime:
        probe = threading.Thread(target=lambda: seen.append(stack.oms.lock.acquire(timeout=0)))
        probe.start()
        probe.join()
        return stack.clock()

    ClockDriftMonitor(stack.oms, server_time, clock=stack.clock).tick()

    assert seen == [False]


def test_naive_server_timestamp_is_missing_data(stack: Stack) -> None:
    naive = datetime(2026, 1, 1)  # sengaja tanpa zona waktu
    monitor = ClockDriftMonitor(stack.oms, lambda: naive, clock=stack.clock)

    assert monitor.tick() is None


def test_unexpected_error_from_the_venue_is_missing_data(stack: Stack) -> None:
    def broken() -> datetime:
        raise KeyError("serverTime")

    monitor = ClockDriftMonitor(stack.oms, broken, clock=stack.clock)

    assert monitor.tick() is None
    assert stack.killswitch.state().global_mode is None


# --- kemampuan venue -----------------------------------------------------------------------


def test_paper_venue_has_no_server_clock(stack: Stack) -> None:
    assert server_clock_of(stack.venue) is None


def test_binance_and_binance_shadow_have_a_server_clock() -> None:
    fake = FakeBinance(usdt="100")
    fake.skew_ms = 7000
    venue = BinanceVenue("binance", fake, ("BTC/USDT",))

    direct = server_clock_of(venue)
    shadowed = server_clock_of(ShadowVenue(venue))

    assert direct is not None
    assert shadowed is not None
    skew = direct() - datetime.now(direct().tzinfo)
    assert timedelta(seconds=6) < skew < timedelta(seconds=8)
    assert shadowed().tzinfo is not None


def test_binance_server_time_without_a_timestamp_is_an_error() -> None:
    fake = FakeBinance(usdt="100")
    fake.public_get_time = lambda _params: {}  # type: ignore[method-assign]
    venue = BinanceVenue("binance", fake, ("BTC/USDT",))

    with pytest.raises(VenueError):
        venue.server_time()


def test_binance_server_time_network_error_is_a_venue_error() -> None:
    import ccxt  # noqa: PLC0415

    fake = FakeBinance(usdt="100")
    fake.fail_next = ccxt.NetworkError("down")
    venue = BinanceVenue("binance", fake, ("BTC/USDT",))

    with pytest.raises(VenueError):
        venue.server_time()
