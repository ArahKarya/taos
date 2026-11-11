"""Pemutus sirkuit PRD 8.3 butir 2/3, termasuk state awal yang dipulihkan (NFR-02)."""

from datetime import UTC, datetime, timedelta

from taos.risk.breakers import POLICY_WINDOW, PolicyRejectionBreaker, VenueErrorBreaker

T0 = datetime(2026, 11, 4, 3, 0, tzinfo=UTC)


def test_restored_policy_events_count_toward_the_threshold() -> None:
    breaker = PolicyRejectionBreaker(events=[T0 + timedelta(seconds=i) for i in range(9)])

    assert breaker.record(T0 + timedelta(seconds=30)) is True


def test_restored_events_outside_the_window_are_dropped_on_record() -> None:
    old = [T0 + timedelta(seconds=i) for i in range(9)]
    breaker = PolicyRejectionBreaker(events=reversed(old))

    assert breaker.record(T0 + POLICY_WINDOW + timedelta(seconds=10)) is False
    assert len(breaker.events()) == 1


def test_events_are_kept_sorted() -> None:
    later, earlier = T0 + timedelta(seconds=5), T0
    breaker = PolicyRejectionBreaker(events=[later, earlier])

    assert breaker.events() == (earlier, later)
    assert breaker.window == POLICY_WINDOW


def test_restored_venue_streak_continues() -> None:
    breaker = VenueErrorBreaker(streaks={"binance": 4})

    assert breaker.streak("binance") == 4
    assert breaker.streak("other") == 0
    assert breaker.record_error("binance") is True


def test_success_resets_the_streak() -> None:
    breaker = VenueErrorBreaker(streaks={"binance": 4})
    breaker.record_success("binance")

    assert breaker.streak("binance") == 0
    assert breaker.record_error("binance") is False
