"""Laporan cakupan dan deteksi celah."""

from decimal import Decimal
from pathlib import Path

import pytest

from taos.datahub.coverage import find_gaps, scan_coverage
from taos.datahub.names import Month
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
from tests.unit.datahub.helpers import MINUTE_MS, ms_of

START = ms_of(2024, 1)


def _row(ms: int) -> Row:
    return Row(ms, Decimal(1), Decimal(2), Decimal(1), Decimal(2), Decimal(3))


def test_find_gaps_reports_each_hole_with_its_missing_count() -> None:
    times = [0, 1, 2, 5, 6, 10]
    assert find_gaps(times, 1) == [(3, 5, 2), (7, 10, 3)]


def test_find_gaps_is_empty_for_a_contiguous_or_short_series() -> None:
    assert find_gaps([0, 1, 2, 3], 1) == []
    assert find_gaps([], 1) == []
    assert find_gaps([7], 1) == []


def test_find_gaps_catches_a_single_missing_candle() -> None:
    assert find_gaps([0, 60_000, 180_000], 60_000) == [(120_000, 180_000, 1)]


@pytest.fixture
def store(tmp_path: Path) -> HubStore:
    return HubStore(tmp_path / "market")


def test_scan_reports_range_candles_missing_and_size(store: HubStore) -> None:
    times = [START, START + MINUTE_MS, START + 4 * MINUTE_MS]  # dua menit hilang
    store.write_month(
        "binance", "BTC/USDT", "1m", Month(2024, 1), [_row(t) for t in times], seal=None
    )
    found = scan_coverage(store.root)
    assert len(found) == 1
    series = found[0]
    assert (series.source, series.symbol, series.timeframe) == ("binance", "BTC/USDT", "1m")
    assert series.first_ms == START
    assert series.last_ms == START + 4 * MINUTE_MS
    assert series.candles == 3
    assert series.expected == 5
    assert series.missing == 2
    assert series.gaps == 1
    assert series.months == 1
    assert series.bytes > 0
    assert series.updated_ms is not None


def test_scan_spans_months_and_counts_an_absent_month_as_missing(store: HubStore) -> None:
    store.write_month(
        "binance", "BTC/USDT", "1d", Month(2024, 1), [_row(ms_of(2024, 1, 31))], seal=None
    )
    store.write_month(
        "binance", "BTC/USDT", "1d", Month(2024, 3), [_row(ms_of(2024, 3, 1))], seal=None
    )
    series = scan_coverage(store.root)[0]
    assert series.candles == 2
    assert series.missing == 29  # 1 Feb - 29 Feb (2024 kabisat)
    assert series.gaps == 1
    assert series.months == 2


def test_scan_lists_configured_series_without_data_as_empty(store: HubStore) -> None:
    store.write_month("binance", "BTC/USDT", "1h", Month(2024, 1), [_row(START)], seal=None)
    found = scan_coverage(
        store.root, configured=[("binance", "BTC/USDT", "1h"), ("binance", "ETH/USDT", "1h")]
    )
    by_symbol = {s.symbol: s for s in found}
    assert by_symbol["ETH/USDT"].candles == 0
    assert by_symbol["ETH/USDT"].first_ms is None
    assert by_symbol["ETH/USDT"].updated_ms is None
    assert by_symbol["BTC/USDT"].candles == 1


def test_scan_of_a_missing_tree_is_empty(tmp_path: Path) -> None:
    assert scan_coverage(tmp_path / "nothing") == []


def test_scan_ignores_foreign_files_and_unsafe_folders(store: HubStore) -> None:
    store.write_month("binance", "BTC/USDT", "1h", Month(2024, 1), [_row(START)], seal=None)
    (store.root / "binance" / "not a symbol").mkdir()
    (store.root / "binance" / "BTC-USDT" / "1h" / "notes.txt").write_text("x")
    (store.root / "binance" / "BTC-USDT" / "9z").mkdir()
    assert [(s.symbol, s.timeframe) for s in scan_coverage(store.root)] == [("BTC/USDT", "1h")]


def test_scan_skips_an_unreadable_month_instead_of_failing(store: HubStore) -> None:
    store.write_month("binance", "BTC/USDT", "1h", Month(2024, 1), [_row(START)], seal=None)
    bad = store.write_month(
        "binance", "BTC/USDT", "1h", Month(2024, 2), [_row(ms_of(2024, 2))], seal=None
    )
    bad.write_bytes(b"junk")
    series = scan_coverage(store.root)[0]
    assert series.candles == 1
    assert series.months == 1
