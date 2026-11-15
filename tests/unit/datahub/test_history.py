"""Riwayat backtest dari hub: hanya bila menutupi rentang, jujur soal celah, tanpa jaringan."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.datahub.history import HubHistory
from taos.datahub.names import Month, from_ms
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
from tests.unit.datahub.fakes import HOUR_MS, NOW
from tests.unit.datahub.helpers import ms_of

D = Decimal
FIRST = ms_of(2024, 2, 1)
LAST_CLOSED = ms_of(2024, 3, 10, 11)  # NOW = 12:30: candle 11:00 tutup 12:00


def _row(ms: int) -> Row:
    return Row(ms, D(100), D("102.5"), D("99.5"), D(101), D("12.5"))


def _fill(store: HubStore, first: int, last: int, *, skip: frozenset[int] = frozenset()) -> None:
    by_month: dict[Month, list[Row]] = {}
    for ms in range(first, last + 1, HOUR_MS):
        if ms not in skip:
            by_month.setdefault(Month.of(from_ms(ms)), []).append(_row(ms))
    for month, rows in by_month.items():
        store.write_month("binance", "BTC/USDT", "1h", month, rows, seal=None)


@pytest.fixture
def store(tmp_path: Path) -> HubStore:
    return HubStore(tmp_path / "market")


def _hub(store: HubStore) -> HubHistory:
    return HubHistory(store, clock=lambda: NOW)


def test_returns_closed_candles_for_a_covered_range(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED)
    start, end = datetime(2024, 2, 10, tzinfo=UTC), datetime(2024, 2, 12, tzinfo=UTC)
    found = _hub(store).slice("binance", "BTC/USDT", "1h", start, end)
    assert found is not None
    assert len(found) == 48
    assert found[0].open_time == start
    assert all(c.closed and c.venue == "binance" and c.timeframe == "1h" for c in found)
    assert found[0].open == D(100)
    assert isinstance(found[0].close, Decimal)


def test_range_ending_now_is_covered_within_the_refresh_lag(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED)
    found = _hub(store).slice("binance", "BTC/USDT", "1h", datetime(2024, 3, 1, tzinfo=UTC), NOW)
    assert found is not None
    assert found[-1].open_time == from_ms(LAST_CLOSED)


def test_stale_hub_does_not_cover_a_range_ending_now(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED - 6 * HOUR_MS)
    assert (
        _hub(store).slice("binance", "BTC/USDT", "1h", datetime(2024, 3, 1, tzinfo=UTC), NOW)
        is None
    )


def test_hub_that_starts_after_the_requested_start_does_not_cover(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED)
    assert (
        _hub(store).slice("binance", "BTC/USDT", "1h", datetime(2024, 1, 20, tzinfo=UTC), NOW)
        is None
    )


def test_other_venue_symbol_or_empty_hub_is_not_covered(store: HubStore) -> None:
    hub = _hub(store)
    start, end = datetime(2024, 2, 10, tzinfo=UTC), datetime(2024, 2, 12, tzinfo=UTC)
    assert hub.slice("binance", "BTC/USDT", "1h", start, end) is None
    _fill(store, FIRST, LAST_CLOSED)
    assert hub.slice("bybit", "BTC/USDT", "1h", start, end) is None
    assert hub.slice("binance", "ETH/USDT", "1h", start, end) is None
    assert hub.slice("binance", "BTC/USDT", "5m", start, end) is None
    assert hub.slice("binance", "../x", "1h", start, end) is None


def test_unaligned_start_is_floored_to_the_grid_like_the_network_path(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED)
    start = datetime(2024, 2, 10, 0, 20, tzinfo=UTC)
    found = _hub(store).slice(
        "binance", "BTC/USDT", "1h", start, datetime(2024, 2, 10, 5, tzinfo=UTC)
    )
    assert found is not None
    assert [c.open_time.hour for c in found] == [1, 2, 3, 4]  # open >= start, seperti cache


def test_exchange_gaps_are_allowed_but_counted_for_the_note(store: HubStore) -> None:
    hole = ms_of(2024, 2, 10, 3)
    _fill(store, FIRST, LAST_CLOSED, skip=frozenset({hole, hole + HOUR_MS}))
    hub = _hub(store)
    found = hub.slice(
        "binance",
        "BTC/USDT",
        "1h",
        datetime(2024, 2, 9, tzinfo=UTC),
        datetime(2024, 2, 11, tzinfo=UTC),
    )
    assert found is not None
    assert len(found) == 46
    assert "2 missing" in (hub.note() or "")


def test_note_names_the_data_hub_and_the_series_used(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED)
    hub = _hub(store)
    assert hub.note() is None  # belum dipakai
    hub.slice(
        "binance",
        "BTC/USDT",
        "1h",
        datetime(2024, 2, 10, tzinfo=UTC),
        datetime(2024, 2, 12, tzinfo=UTC),
    )
    note = hub.note()
    assert note is not None
    assert "Data Hub" in note
    assert "BTC/USDT 1h" in note
    assert "real market" in note


def test_corrupt_hub_files_fall_back_instead_of_failing_the_backtest(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED)
    path = store.month_path("binance", "BTC/USDT", "1h", Month(2024, 2))
    path.write_bytes(b"garbage")
    start, end = datetime(2024, 2, 10, tzinfo=UTC), datetime(2024, 2, 12, tzinfo=UTC)
    assert _hub(store).slice("binance", "BTC/USDT", "1h", start, end) is None


def test_requested_range_in_the_future_is_clamped_to_now(store: HubStore) -> None:
    _fill(store, FIRST, LAST_CLOSED)
    found = _hub(store).slice(
        "binance", "BTC/USDT", "1h", datetime(2024, 3, 1, tzinfo=UTC), NOW + timedelta(days=3)
    )
    assert found is not None
    assert found[-1].open_time == from_ms(LAST_CLOSED)
