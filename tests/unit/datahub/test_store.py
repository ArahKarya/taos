"""Penyimpanan parquet hub: atomik, deterministik, desimal eksak, validasi baca, izin."""

import os
import stat
from decimal import Decimal
from pathlib import Path

import pytest

from taos.datahub.errors import DataHubError, DataIntegrityError, HubBusyError
from taos.datahub.lock import writer_lock
from taos.datahub.names import Month
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
from tests.unit.datahub.helpers import MINUTE_MS, ms_of

JAN = Month(2024, 1)
START = ms_of(2024, 1)
D = Decimal


def _rows(count: int, *, start: int = START, close: str = "100.5") -> list[Row]:
    return [
        Row(start + i * MINUTE_MS, D("100"), D("101.25"), D("99.5"), D(close), D("1.00000001"))
        for i in range(count)
    ]


@pytest.fixture
def store(tmp_path: Path) -> HubStore:
    return HubStore(tmp_path / "data" / "market")


def test_write_then_read_round_trips_exact_decimals(store: HubStore) -> None:
    rows = [
        Row(
            START,
            D("0.00000001"),
            D("0.00000002"),
            D("0.00000001"),
            D("0.00000002"),
            D("12345678.12345678"),
        )
    ]
    store.write_month("binance", "BTC/USDT", "1m", JAN, rows, seal=None)
    back = store.read_rows("binance", "BTC/USDT", "1m", START, START + MINUTE_MS)
    assert back == rows
    assert all(isinstance(v, Decimal) for v in (back[0].open, back[0].volume))


def test_layout_is_source_symbol_timeframe_month(store: HubStore) -> None:
    path = store.write_month("binance", "BTC/USDT", "1h", JAN, _rows(1), seal=None)
    assert path == store.root / "binance" / "BTC-USDT" / "1h" / "2024-01.parquet"
    assert path.is_file()


def test_same_input_gives_byte_identical_files(store: HubStore, tmp_path: Path) -> None:
    first = store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(500), seal="archive")
    other = HubStore(tmp_path / "other")
    second = other.write_month("binance", "BTC/USDT", "1m", JAN, _rows(500), seal="archive")
    assert first.read_bytes() == second.read_bytes()


def test_write_is_atomic_when_the_rename_fails(
    store: HubStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(10), seal=None)
    before = path.read_bytes()

    def boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(20), seal=None)
    monkeypatch.undo()
    assert path.read_bytes() == before  # berkas lama utuh
    assert [p.name for p in path.parent.iterdir()] == ["2024-01.parquet"]  # tanpa sisa tmp


def test_write_never_exposes_a_partial_file_while_copying(
    store: HubStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    real = os.replace

    def spy(src: str | Path, dst: str | Path) -> None:
        seen.append(sorted(p.name for p in Path(dst).parent.iterdir()))
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(3), seal=None)
    assert "2024-01.parquet" not in seen[0]  # final baru muncul lewat rename
    assert any(name.startswith(".2024-01.parquet.tmp") for name in seen[0])


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            [
                Row(START + MINUTE_MS, D(1), D(1), D(1), D(1), D(0)),
                Row(START, D(1), D(1), D(1), D(1), D(0)),
            ],
            "increasing",
        ),
        ([Row(START + 5, D(1), D(1), D(1), D(1), D(0))], "grid"),
        ([Row(ms_of(2024, 2), D(1), D(1), D(1), D(1), D(0))], "outside"),
        ([], "no candles"),
    ],
)
def test_write_rejects_invalid_months(store: HubStore, rows: list[Row], message: str) -> None:
    with pytest.raises(DataIntegrityError, match=message):
        store.write_month("binance", "BTC/USDT", "1m", JAN, rows, seal=None)
    assert not (store.root / "binance").exists()


def test_unsafe_names_never_reach_the_filesystem(store: HubStore) -> None:
    for symbol in ("../BTC/USDT", "BTC/USDT/../x", "btc/usdt", "BTC\x00/USDT"):
        with pytest.raises(DataHubError):
            store.write_month("binance", symbol, "1m", JAN, _rows(1), seal=None)
    with pytest.raises(DataHubError):
        store.write_month("../x", "BTC/USDT", "1m", JAN, _rows(1), seal=None)
    with pytest.raises(DataHubError):
        store.write_month("binance", "BTC/USDT", "2m", JAN, _rows(1), seal=None)
    assert not store.root.exists()


def test_month_infos_report_counts_range_and_seal(store: HubStore) -> None:
    store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(10), seal="archive")
    store.write_month(
        "binance", "BTC/USDT", "1m", Month(2024, 2), _rows(4, start=ms_of(2024, 2)), seal=None
    )
    infos = store.month_infos("binance", "BTC/USDT", "1m")
    assert infos[JAN].count == 10
    assert infos[JAN].first_ms == START
    assert infos[JAN].last_ms == START + 9 * MINUTE_MS
    assert infos[JAN].seal == "archive"
    assert infos[Month(2024, 2)].seal is None
    assert store.month_infos("binance", "ETH/USDT", "1m") == {}


def test_read_rows_spans_months_and_clips_to_the_range(store: HubStore) -> None:
    feb = ms_of(2024, 2)
    store.write_month(
        "binance", "BTC/USDT", "1m", JAN, _rows(5, start=ms_of(2024, 1, 31, 23, 55)), seal=None
    )
    store.write_month("binance", "BTC/USDT", "1m", Month(2024, 2), _rows(5, start=feb), seal=None)
    rows = store.read_rows(
        "binance", "BTC/USDT", "1m", ms_of(2024, 1, 31, 23, 58), feb + 2 * MINUTE_MS
    )
    assert [r.open_ms for r in rows] == [feb - 2 * MINUTE_MS, feb - MINUTE_MS, feb, feb + MINUTE_MS]


def test_read_rows_of_an_unknown_series_is_empty(store: HubStore) -> None:
    assert store.read_rows("binance", "BTC/USDT", "1m", START, START + 10) == []


def test_read_rows_detects_a_corrupt_file(store: HubStore) -> None:
    path = store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(3), seal=None)
    path.write_bytes(b"not parquet")
    with pytest.raises(DataIntegrityError):
        store.read_rows("binance", "BTC/USDT", "1m", START, START + 3 * MINUTE_MS)


def test_read_rows_detects_ohlc_violations_in_a_tampered_file(
    store: HubStore, tmp_path: Path
) -> None:
    import duckdb  # noqa: PLC0415 - hanya untuk merusak berkas

    path = store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(3), seal=None)
    bad = path.with_suffix(".bad")
    conn = duckdb.connect(":memory:")
    select = "SELECT open_time, open, high - 50 AS high, low, close, volume"
    conn.execute(f"COPY ({select} FROM read_parquet('{path}')) TO '{bad}' (FORMAT PARQUET)")
    conn.close()
    bad.replace(path)
    with pytest.raises(DataIntegrityError, match="high/low"):
        store.read_rows("binance", "BTC/USDT", "1m", START, START + 3 * MINUTE_MS)


def test_shared_tree_files_are_group_readable_and_private_tree_is_private(tmp_path: Path) -> None:
    root = tmp_path / "private" / "market"
    path = HubStore(root).write_month("binance", "BTC/USDT", "1m", JAN, _rows(2), seal=None)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_shared_tree_gets_0640_files_and_0750_dirs(tmp_path: Path) -> None:
    root = tmp_path / "market"
    root.mkdir(mode=0o750)
    root.chmod(0o2750)
    if not root.stat().st_mode & stat.S_ISGID:
        pytest.skip("filesystem does not keep setgid")
    path = HubStore(root).write_month("binance", "BTC/USDT", "1m", JAN, _rows(2), seal=None)
    if not path.parent.stat().st_mode & stat.S_ISGID:
        pytest.skip("setgid is not inherited by new folders here (Linux does; macOS does not)")
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert stat.S_IMODE(path.parent.stat().st_mode) & 0o777 == 0o750
    assert path.parent.stat().st_mode & stat.S_ISGID  # warisan setgid tidak hilang


def test_shared_mode_is_applied_when_the_tree_is_provisioned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Perilaku Linux (setgid diwarisi) disimulasikan: semua folder dianggap dibagi."""
    monkeypatch.setattr("taos.config.share.is_shared", lambda _directory: True)
    monkeypatch.setattr("taos.datahub.perms.share.is_shared", lambda _directory: True)
    previous = os.umask(0o077)  # seperti UMask=0077 pada unit systemd
    try:
        path = HubStore(tmp_path / "market").write_month(
            "binance", "BTC/USDT", "1m", JAN, _rows(2), seal=None
        )
        assert os.umask(previous) == 0o077  # umask proses dipulihkan
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    for folder in (path.parent, path.parent.parent, path.parent.parent.parent):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o750


def test_writer_lock_allows_one_writer(tmp_path: Path) -> None:
    root = tmp_path / "market"
    with writer_lock(root), pytest.raises(HubBusyError), writer_lock(root):
        pass
    with writer_lock(root):  # lepas setelah blok pertama
        pass


def test_stale_temp_files_are_cleaned(store: HubStore) -> None:
    series = store.root / "binance" / "BTC-USDT" / "1m"
    series.mkdir(parents=True)
    stale = series / ".2024-01.parquet.tmp-1-abc"
    stale.write_bytes(b"x")
    os.utime(stale, (1, 1))
    fresh = series / ".2024-02.parquet.tmp-1-abc"
    fresh.write_bytes(b"x")
    assert store.clean_stale_temps(max_age_s=3600) == 1
    assert not stale.exists()
    assert fresh.exists()


def test_a_corrupt_month_is_skipped_by_infos_and_repaired_by_the_next_write(
    store: HubStore,
) -> None:
    store.write_month("binance", "BTC/USDT", "1m", JAN, _rows(5), seal=None)
    feb = Month(2024, 2)
    path = store.write_month(
        "binance", "BTC/USDT", "1m", feb, _rows(5, start=ms_of(2024, 2)), seal=None
    )
    path.write_bytes(b"junk")
    infos = store.month_infos("binance", "BTC/USDT", "1m")
    assert list(infos) == [JAN]  # bulan rusak tidak membunuh seri; sinkron berikut menulis ulang
    store.write_month("binance", "BTC/USDT", "1m", feb, _rows(5, start=ms_of(2024, 2)), seal=None)
    assert sorted(store.month_infos("binance", "BTC/USDT", "1m")) == [JAN, feb]
