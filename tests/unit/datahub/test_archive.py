"""Arsip data.binance.vision: checksum, zip aman, CSV ms/µs, validasi baris."""

import io
import zipfile
from decimal import Decimal

import pytest

from taos.datahub.archive import (
    MAX_CSV_BYTES,
    extract_csv,
    normalize_timestamp,
    parse_checksum,
    parse_klines,
    verify_checksum,
)
from taos.datahub.errors import ArchiveError, ChecksumError, DataIntegrityError
from taos.datahub.names import Month
from tests.unit.datahub.helpers import (
    MINUTE_MS,
    checksum_file,
    csv_text,
    kline_row,
    make_zip,
    ms_of,
)

JAN = ms_of(2024, 1)
FEB = ms_of(2024, 2)
NAME = "BTCUSDT-1m-2024-01"


def _window() -> tuple[int, int]:
    return Month(2024, 1).span()


def test_normalize_timestamp_accepts_milliseconds_and_microseconds() -> None:
    assert normalize_timestamp(JAN) == JAN
    assert normalize_timestamp(JAN * 1000) == JAN  # arsip spot sejak 2025-01-01: mikrodetik


def test_normalize_timestamp_rejects_fractional_microseconds() -> None:
    with pytest.raises(ArchiveError):
        normalize_timestamp(JAN * 1000 + 7)


def test_parse_klines_reads_millisecond_rows() -> None:
    rows = parse_klines(csv_text([kline_row(JAN), kline_row(JAN + MINUTE_MS)]), "1m", _window())
    assert [r.open_ms for r in rows] == [JAN, JAN + MINUTE_MS]
    assert rows[0].open == Decimal("100.00")
    assert rows[0].high == Decimal("102.50")
    assert rows[0].volume == Decimal("12.5")


def test_parse_klines_reads_microsecond_rows_and_tolerates_a_header() -> None:
    year25 = ms_of(2025, 1)
    data = csv_text(
        [kline_row(year25, micro=True), kline_row(year25 + MINUTE_MS, micro=True)], header=True
    )
    rows = parse_klines(data, "1m", Month(2025, 1).span())
    assert [r.open_ms for r in rows] == [year25, year25 + MINUTE_MS]


def test_parse_klines_mixed_units_in_one_file_still_normalise() -> None:
    data = csv_text([kline_row(JAN), kline_row(JAN + MINUTE_MS, micro=True)])
    rows = parse_klines(data, "1m", _window())
    assert [r.open_ms for r in rows] == [JAN, JAN + MINUTE_MS]


@pytest.mark.parametrize(
    "bad_row",
    [
        "x,1,2,3,4,5,6",  # waktu bukan angka
        f"{JAN},0,1,1,1,1,0",  # harga nol
        f"{JAN},100,99,98,99,1,0",  # high < open
        f"{JAN},100,101,99,100,-1,0",  # volume negatif
        f"{JAN},100.123456789,101,99,100,1,0",  # lebih dari 8 desimal: tidak muat tanpa pembulatan
        f"{JAN},NaN,1,1,1,1,0",
        f"{JAN},1,2",  # kolom kurang
    ],
)
def test_parse_klines_rejects_bad_rows(bad_row: str) -> None:
    with pytest.raises(DataIntegrityError):
        parse_klines((bad_row + "\n").encode(), "1m", _window())


def test_parse_klines_rejects_unsorted_duplicate_misaligned_and_out_of_window() -> None:
    first, second = kline_row(JAN + MINUTE_MS), kline_row(JAN)
    for rows in ([first, second], [first, first], [kline_row(JAN + 5)], [kline_row(FEB)]):
        with pytest.raises(DataIntegrityError):
            parse_klines(csv_text(rows), "1m", _window())


def test_parse_klines_empty_file_is_an_error() -> None:
    with pytest.raises(DataIntegrityError):
        parse_klines(b"", "1m", _window())


def test_parse_checksum_extracts_digest_for_the_expected_file() -> None:
    data = make_zip(f"{NAME}.csv", csv_text([kline_row(JAN)]))
    digest = parse_checksum(checksum_file(data, f"{NAME}.zip"), f"{NAME}.zip")
    assert len(digest) == 64


def test_parse_checksum_rejects_wrong_filename_and_garbage() -> None:
    data = make_zip(f"{NAME}.csv", b"x")
    with pytest.raises(ChecksumError):
        parse_checksum(checksum_file(data, "OTHER.zip"), f"{NAME}.zip")
    with pytest.raises(ChecksumError):
        parse_checksum(b"not a checksum", f"{NAME}.zip")


def test_verify_checksum_accepts_match_and_rejects_tampered_bytes() -> None:
    data = make_zip(f"{NAME}.csv", csv_text([kline_row(JAN)]))
    digest = parse_checksum(checksum_file(data, f"{NAME}.zip"), f"{NAME}.zip")
    verify_checksum(data, digest)
    with pytest.raises(ChecksumError):
        verify_checksum(data + b"\x00", digest)


def test_extract_csv_returns_the_single_expected_member() -> None:
    payload = csv_text([kline_row(JAN)])
    assert extract_csv(make_zip(f"{NAME}.csv", payload), f"{NAME}.csv") == payload


@pytest.mark.parametrize(
    "member", ["../evil.csv", "/abs.csv", "sub/BTCUSDT-1m-2024-01.csv", "other.csv"]
)
def test_extract_csv_rejects_unexpected_or_traversing_member_names(member: str) -> None:
    with pytest.raises(ArchiveError):
        extract_csv(make_zip(member, b"1,2,3"), f"{NAME}.csv")


def test_extract_csv_rejects_more_than_one_member() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{NAME}.csv", b"a")
        archive.writestr("extra.txt", b"b")
    with pytest.raises(ArchiveError):
        extract_csv(buffer.getvalue(), f"{NAME}.csv")


def test_extract_csv_rejects_oversized_member_without_inflating_it() -> None:
    bomb = make_zip(f"{NAME}.csv", b"0" * (MAX_CSV_BYTES + 1))
    assert len(bomb) < 1_000_000  # kecil di jaringan, besar saat dibuka
    with pytest.raises(ArchiveError):
        extract_csv(bomb, f"{NAME}.csv")


def test_extract_csv_rejects_garbage_bytes() -> None:
    with pytest.raises(ArchiveError):
        extract_csv(b"PK-not-a-zip", f"{NAME}.csv")
