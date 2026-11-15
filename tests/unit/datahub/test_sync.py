"""Sinkronisasi hub: arsip dulu, REST untuk sisa, resumable, hanya candle tertutup."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from taos.datahub.names import Month, from_ms
from taos.datahub.store import HubStore
from taos.datahub.sync import Event, Syncer
from tests.unit.datahub.fakes import (
    HOUR_MS,
    NOW,
    FakeArchives,
    FakeRest,
    bad_archive,
    bad_checksum,
    hour_csv,
)
from tests.unit.datahub.helpers import ms_of

SYMBOL = "BTC/USDT"
FIRST = ms_of(2024, 1, 5)
JAN = Month(2024, 1)
FEB = Month(2024, 2)
MAR = Month(2024, 3)
LAST_OPEN = ms_of(2024, 3, 10, 12)  # candle 12:00 masih berjalan pada NOW (12:30)


def _jan() -> bytes:
    return hour_csv(FIRST, 27 * 24)


def _feb() -> bytes:
    return hour_csv(ms_of(2024, 2), 29 * 24)


def _rest() -> FakeRest:
    rest = FakeRest()
    rest.add(SYMBOL, "1h", FIRST, LAST_OPEN)
    return rest


def _archives() -> FakeArchives:
    return FakeArchives({(False, "2024-01"): _jan(), (False, "2024-02"): _feb()})


def _syncer(
    store: HubStore,
    archives: FakeArchives,
    rest: FakeRest,
    events: list[Event] | None = None,
    now: datetime = NOW,
) -> Syncer:
    return Syncer(
        store,
        archives,
        rest,
        clock=lambda: now,
        progress=(events.append if events is not None else None),
    )


@pytest.fixture
def store(tmp_path: Path) -> HubStore:
    return HubStore(tmp_path / "market")


def _times(store: HubStore, month: Month) -> list[int]:
    return [r.open_ms for r in store.read_month_rows("binance", SYMBOL, "1h", month)]


def test_fresh_backfill_uses_archives_for_closed_months_and_rest_for_the_tail(
    store: HubStore,
) -> None:
    archives, rest = _archives(), _rest()
    result = _syncer(store, archives, rest).sync(SYMBOL, "1h")
    assert result.status == "ok"
    infos = store.month_infos("binance", SYMBOL, "1h")
    assert infos[JAN].seal == "archive"
    assert infos[FEB].seal == "archive"
    assert infos[MAR].seal is None  # bulan berjalan tak pernah tersegel
    assert infos[JAN].first_ms == FIRST
    assert infos[JAN].count == 27 * 24
    assert infos[FEB].count == 29 * 24
    # Maret: dari 1 Maret sampai candle tertutup terakhir (11:00), candle 12:00 belum tertutup.
    assert infos[MAR].last_ms == LAST_OPEN - HOUR_MS
    assert infos[MAR].count == 9 * 24 + 12
    assert (False, "2024-01") in archives.calls


def test_second_run_is_idempotent_and_skips_complete_and_sealed_months(store: HubStore) -> None:
    _syncer(store, _archives(), _rest()).sync(SYMBOL, "1h")
    archives, rest = _archives(), _rest()
    result = _syncer(store, archives, rest).sync(SYMBOL, "1h")
    assert result.status == "ok"
    assert result.months_written == 0
    assert archives.calls == []  # tidak ada unduhan ulang
    pages = [c for c in rest.calls if c[2] not in (0, None)]
    # Bulan berjalan: hanya ekornya (10 candle terakhir) yang diambil ulang, satu halaman.
    assert len(pages) == 1
    assert pages[0][2] == LAST_OPEN - 10 * HOUR_MS


def test_only_closed_candles_are_stored(store: HubStore) -> None:
    _syncer(store, _archives(), _rest()).sync(SYMBOL, "1h")
    assert LAST_OPEN not in _times(store, MAR)
    for row in store.read_month_rows("binance", SYMBOL, "1h", MAR):
        assert from_ms(row.open_ms) + timedelta(hours=1) <= NOW


def test_new_closed_candles_are_appended_on_a_later_run(store: HubStore) -> None:
    _syncer(store, _archives(), _rest()).sync(SYMBOL, "1h")
    later = NOW + timedelta(hours=3)
    rest = FakeRest(later)
    rest.add(SYMBOL, "1h", FIRST, LAST_OPEN + 3 * HOUR_MS)
    result = _syncer(store, _archives(), rest, now=later).sync(SYMBOL, "1h")
    assert result.rows_written > 0
    assert _times(store, MAR)[-1] == LAST_OPEN + 2 * HOUR_MS


def test_checksum_failure_falls_back_to_rest_and_reports_a_code(store: HubStore) -> None:
    archives = FakeArchives({(False, "2024-01"): _jan(), (False, "2024-02"): bad_checksum()})
    events: list[Event] = []
    result = _syncer(store, archives, _rest(), events).sync(SYMBOL, "1h")
    assert result.status == "ok"
    feb = [e for e in events if e.month == "2024-02"]
    assert feb[-1].status == "rest"
    assert feb[-1].error == "checksum"
    assert store.month_infos("binance", SYMBOL, "1h")[FEB].count == 29 * 24  # data resmi dari REST
    assert store.month_infos("binance", SYMBOL, "1h")[JAN].seal == "archive"


def test_corrupt_archive_rows_are_never_stored(store: HubStore) -> None:
    broken = _jan().replace(b"102.50", b"90.00", 1)  # high < open: baris rusak
    archives = FakeArchives({(False, "2024-01"): broken, (False, "2024-02"): _feb()})
    _syncer(store, archives, _rest()).sync(SYMBOL, "1h")
    rows = store.read_month_rows("binance", SYMBOL, "1h", JAN)
    assert all(r.high >= r.low for r in rows)
    assert len(rows) == 27 * 24  # lengkap dari REST


def test_unreadable_archive_also_falls_back(store: HubStore) -> None:
    archives = FakeArchives({(False, "2024-01"): bad_archive(), (False, "2024-02"): _feb()})
    events: list[Event] = []
    _syncer(store, archives, _rest(), events).sync(SYMBOL, "1h")
    assert [e.error for e in events if e.month == "2024-01"][-1] == "archive"


def test_exchange_gaps_inside_a_sealed_archive_month_are_not_retried(store: HubStore) -> None:
    holey = hour_csv(FIRST, 27 * 24, skip=frozenset({10, 11}))
    rest = FakeRest()
    rest.add(
        SYMBOL, "1h", FIRST, LAST_OPEN, skip=frozenset({FIRST + 10 * HOUR_MS, FIRST + 11 * HOUR_MS})
    )
    archives = FakeArchives({(False, "2024-01"): holey, (False, "2024-02"): _feb()})
    _syncer(store, archives, rest).sync(SYMBOL, "1h")
    again = FakeArchives({(False, "2024-01"): holey, (False, "2024-02"): _feb()})
    _syncer(store, again, rest).sync(SYMBOL, "1h")
    assert again.calls == []  # bulan tersegel: celah bursa diterima, tidak diunduh ulang
    assert len(_times(store, JAN)) == 27 * 24 - 2


def test_current_month_uses_daily_archives_for_whole_missing_days(store: HubStore) -> None:
    daily = {(True, f"2024-03-{d:02d}"): hour_csv(ms_of(2024, 3, d), 24) for d in range(1, 10)}
    archives = FakeArchives({(False, "2024-01"): _jan(), (False, "2024-02"): _feb(), **daily})
    rest = _rest()
    _syncer(store, archives, rest).sync(SYMBOL, "1h")
    assert sum(1 for daily_flag, _p in archives.calls if daily_flag) == 9
    mar = _times(store, MAR)
    assert mar[0] == ms_of(2024, 3)
    assert mar[-1] == LAST_OPEN - HOUR_MS
    assert len(mar) == 9 * 24 + 12
    pages = [c for c in rest.calls if c[2] not in (0, None)]
    assert len(pages) == 1  # hanya sisa hari ke-10 lewat REST


def test_budget_stop_is_resumable(store: HubStore) -> None:
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0, 100.0, 100.0])
    syncer = Syncer(
        store, _archives(), _rest(), clock=lambda: NOW, monotonic=lambda: next(ticks, 100.0)
    )
    result = syncer.sync(SYMBOL, "1h", budget_s=50)
    assert result.status == "stopped"
    assert JAN in store.month_infos("binance", SYMBOL, "1h")
    assert MAR not in store.month_infos("binance", SYMBOL, "1h")
    finished = _syncer(store, _archives(), _rest()).sync(SYMBOL, "1h")
    assert finished.status == "ok"
    assert MAR in store.month_infos("binance", SYMBOL, "1h")


def test_since_limits_the_months_fetched(store: HubStore) -> None:
    archives = _archives()
    _syncer(store, archives, _rest()).sync(SYMBOL, "1h", since=datetime(2024, 2, 1, tzinfo=UTC))
    assert (False, "2024-01") not in archives.calls
    assert JAN not in store.month_infos("binance", SYMBOL, "1h")
    assert FEB in store.month_infos("binance", SYMBOL, "1h")


def test_rest_failure_for_the_probe_is_a_series_error_not_a_crash(store: HubStore) -> None:
    result = _syncer(store, _archives(), FakeRest(fail=True)).sync(SYMBOL, "1h")
    assert result.status == "error"
    assert result.error == "rest_unavailable"
    assert store.month_infos("binance", SYMBOL, "1h") == {}


def test_unknown_symbol_without_rest_data_reports_no_data(store: HubStore) -> None:
    result = _syncer(store, _archives(), FakeRest()).sync(SYMBOL, "1h")
    assert result.status == "error"
    assert result.error == "no_data"


def test_closed_month_without_an_archive_stays_unsealed_until_it_is_old_enough(
    store: HubStore,
) -> None:
    rest = FakeRest()  # Februari punya lubang asli bursa, jadi tak pernah "lengkap"
    rest.add(SYMBOL, "1h", FIRST, LAST_OPEN, skip=frozenset({ms_of(2024, 2, 10, 3)}))
    archives = FakeArchives({(False, "2024-01"): _jan()})  # Februari: arsip 404
    just_after = datetime(2024, 3, 2, 12, 30, tzinfo=UTC)
    rest.now = just_after
    _syncer(store, archives, rest, now=just_after).sync(
        SYMBOL, "1h", since=datetime(2024, 2, 1, tzinfo=UTC)
    )
    assert (
        store.month_infos("binance", SYMBOL, "1h")[FEB].seal is None
    )  # arsip bulanan mungkin belum terbit
    old = datetime(2024, 3, 10, 12, 30, tzinfo=UTC)
    rest.now = old
    _syncer(store, archives, rest, now=old).sync(
        SYMBOL, "1h", since=datetime(2024, 2, 1, tzinfo=UTC)
    )
    assert store.month_infos("binance", SYMBOL, "1h")[FEB].seal == "rest"


def test_progress_events_carry_only_codes_and_counts(store: HubStore) -> None:
    events: list[Event] = []
    _syncer(store, _archives(), _rest(), events).sync(SYMBOL, "1h")
    assert {e.kind for e in events} == {"month", "series"}
    assert events[-1].kind == "series"
    assert [e.month for e in events if e.kind == "month"] == ["2024-01", "2024-02", "2024-03"]
    assert all(e.rows >= 0 for e in events)


def test_lane_is_asked_before_every_rest_page(store: HubStore) -> None:
    paced: list[int] = []
    rest = _rest()
    syncer = Syncer(
        store, _archives(), rest, clock=lambda: NOW, pace=lambda: paced.append(len(rest.calls))
    )
    syncer.sync(SYMBOL, "1h")
    assert len(paced) == len(rest.calls)


def test_a_candle_the_source_calls_unclosed_is_never_stored(store: HubStore) -> None:
    """Jam sumber tertinggal dari jam kita: bendera `closed` sumber tetap menang."""
    rest = FakeRest(datetime(2024, 3, 10, 11, 30, tzinfo=UTC))  # candle 11:00 belum tutup di sana
    rest.add(SYMBOL, "1h", FIRST, LAST_OPEN)
    _syncer(store, _archives(), rest).sync(SYMBOL, "1h")
    assert _times(store, MAR)[-1] == LAST_OPEN - 2 * HOUR_MS
