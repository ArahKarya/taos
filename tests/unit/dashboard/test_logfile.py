"""Pembaca log `taos.log` untuk API U2 (B59): urai, paginasi mundur, filter, redaksi, batas."""

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from taos.dashboard import logfile
from taos.dashboard.logfile import LogFilter, LogTail, read_page

LINE = "2026-11-11 04:59:{s:02d},{ms:03d} {level} {logger} [{session}] {message}\n"

# Rahasia yang ditanam (bentuk nyata, nilai karangan).
API_KEY = "vmPUZE6mv9SD5VNHk4HlWFsOrBGmDZ7Ei0o0QhQ5Sh2tcCHG3TxRmfU8yLj"
BOT_TOKEN = "123456789:AAH-x_Y9zQw8vU7tS6rR5qP4oO3nN2mM1lK"
WALLET_B58 = "5Kd3NBUAdUnhyzenEwVLy9pBKxSwXvE9FMPyR4UKZvpe6E3AgLr" + "4ZmGx2Y8wQ9rT5uV7nB3cX1"
WALLET_HEX = "0x4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318"
WEBHOOK = "Zx9_Kq-2mN8_pR4-tV6_wY1-aB3_cD5-eF7gH8jK9"
SHORT_SECRET = "hunter2pass"
PLANTS = (
    f"key {API_KEY}",
    f"telegram https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
    f"bare bot token {BOT_TOKEN}",
    f"wallet {WALLET_B58}",
    f"evm {WALLET_HEX}",
    f"webhook secret {WEBHOOK}",
    "feed https://user:hunter2pass@example.com/rss",
    f"env BINANCE_API_SECRET={SHORT_SECRET}",
    f'json {{"api_key": "{SHORT_SECRET}", "x": 1}}',
    f"hook https://example.com/h?token={SHORT_SECRET}&a=1",
    f"password: {SHORT_SECRET}",
)
LEAKS = (API_KEY, BOT_TOKEN, "AAH-x_Y9zQw8vU7tS6rR5qP4oO3nN2mM1lK", WALLET_B58, WALLET_HEX[2:],
         WEBHOOK, SHORT_SECRET)  # fmt: skip


def _line(i: int, message: str, *, level: str = "INFO", logger_name: str = "taos.oms") -> str:
    return LINE.format(s=i % 60, ms=i % 1000, level=level, logger=logger_name, session="-",
                       message=message)  # fmt: skip


def _write(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _logs(tmp_path: Path, lines: list[str]) -> Path:
    _write(tmp_path / "logs" / "taos.log", lines)
    return tmp_path / "logs"


def test_parses_header_session_and_local_time(tmp_path: Path) -> None:
    session = "3f1c9a52-6d0e-4a51-9a3b-1c2d3e4f5a6b"
    raw = f"2026-11-11 04:59:30,007 WARNING taos.oms.sync [{session}] reconcile slow\n"
    page = read_page(_logs(tmp_path, [raw]), LogFilter(), cursor=None, limit=10)
    [rec] = page.records

    expected = datetime(2026, 11, 11, 4, 59, 30, 7000).astimezone(UTC)  # zona lokal penulis
    assert rec.ts == expected
    assert (rec.level, rec.logger, rec.session) == ("WARNING", "taos.oms.sync", session)
    assert rec.message == "reconcile slow"
    assert rec.detail is None


def test_traceback_lines_join_the_record_above(tmp_path: Path) -> None:
    lines = [
        _line(1, "first"),
        _line(2, "boom", level="ERROR"),
        "Traceback (most recent call last):\n",
        '  File "/opt/taos/src/taos/x.py", line 3, in f\n',
        "ValueError: bad\n",
        _line(3, "after"),
    ]
    page = read_page(_logs(tmp_path, lines), LogFilter(), cursor=None, limit=10)

    assert [r.message for r in page.records] == ["after", "boom", "first"]
    boom = page.records[1]
    assert boom.detail is not None
    assert "ValueError: bad" in boom.detail
    assert "/opt/taos" not in boom.detail  # path absolut diringkas


def test_orphan_lines_without_header_are_kept_with_null_level(tmp_path: Path) -> None:
    page = read_page(_logs(tmp_path, ["garbage line\n", _line(1, "ok")]), LogFilter(), None, 10)

    assert [(r.level, r.message) for r in page.records] == [("INFO", "ok"), (None, "garbage line")]


def test_pages_newest_first_and_continue_into_rotated_backup(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    _write(logs / "taos.log.1", [_line(i, f"old {i}") for i in range(5)])
    _write(logs / "taos.log", [_line(10 + i, f"new {i}") for i in range(3)])
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        page = read_page(logs, LogFilter(), cursor=cursor, limit=2)
        seen.extend(r.message for r in page.records)
        cursor = page.next_cursor
        if cursor is None:
            break

    assert seen == ["new 2", "new 1", "new 0", "old 4", "old 3", "old 2", "old 1", "old 0"]


def test_cursor_survives_rotation(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [_line(i, f"m{i}") for i in range(4)])
    first = read_page(logs, LogFilter(), cursor=None, limit=2)
    os.replace(logs / "taos.log", logs / "taos.log.1")  # RotatingFileHandler: rename
    _write(logs / "taos.log", [_line(30, "fresh")])
    second = read_page(logs, LogFilter(), cursor=first.next_cursor, limit=10)

    assert [r.message for r in first.records] == ["m3", "m2"]
    assert [r.message for r in second.records] == ["m1", "m0"]
    assert not second.cursor_expired


def test_cursor_into_a_vanished_file_is_expired(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [_line(i, f"m{i}") for i in range(4)])
    first = read_page(logs, LogFilter(), cursor=None, limit=2)
    # Pindahkan keluar folder log (bukan unlink): di ext4/overlayfs inode yang di-unlink langsung
    # dipakai ulang oleh berkas baru, sehingga test bergantung pada sifat tmpfs.
    (logs / "taos.log").rename(tmp_path / "vanished.log")
    _write(logs / "taos.log", [_line(30, "fresh")])
    page = read_page(logs, LogFilter(), cursor=first.next_cursor, limit=10)

    assert page.cursor_expired
    assert page.records == ()
    assert page.next_cursor is None


def test_filters_level_source_and_query(tmp_path: Path) -> None:
    lines = [
        _line(1, "fill ok", logger_name="taos.oms"),
        _line(2, "feed slow", level="WARNING", logger_name="taos.marketdata.ws"),
        _line(3, "oms broke", level="ERROR", logger_name="taos.oms.sync"),
        _line(4, "omsx other", level="ERROR", logger_name="taos.omsx"),
    ]
    logs = _logs(tmp_path, lines)

    def messages(flt: LogFilter) -> list[str]:
        return [r.message for r in read_page(logs, flt, None, 50).records]

    assert messages(LogFilter(min_level=30)) == ["omsx other", "oms broke", "feed slow"]
    assert messages(LogFilter(source="taos.oms")) == ["oms broke", "fill ok"]
    assert messages(LogFilter(query="FEED")) == ["feed slow"]


@pytest.mark.parametrize("plant", PLANTS)
def test_planted_secrets_never_leave_message_or_detail(tmp_path: Path, plant: str) -> None:
    lines = [_line(1, plant, level="ERROR"), f"  detail {plant}\n"]
    [rec] = read_page(_logs(tmp_path, lines), LogFilter(), None, 10).records

    out = f"{rec.message}\n{rec.detail}"
    for leaked in LEAKS:
        assert leaked not in out, (plant, out)
    assert "***" in rec.message


def test_query_cannot_probe_for_a_secret(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [_line(1, f"key {API_KEY}")])

    assert read_page(logs, LogFilter(query=API_KEY[:20]), None, 10).records == ()


def test_long_line_is_capped_and_cut_secret_does_not_leak(tmp_path: Path) -> None:
    filler = "x " * 3990  # 7980 karakter, lalu kunci yang melewati batas potong mentah
    rec = read_page(_logs(tmp_path, [_line(1, filler + API_KEY + " tail" * 50_000)]),
                    LogFilter(), None, 10).records[0]  # fmt: skip

    assert len(rec.message) <= logfile.MAX_MESSAGE
    assert rec.truncated
    for size in range(12, len(API_KEY)):
        assert API_KEY[:size] not in rec.message


def test_detail_is_capped(tmp_path: Path) -> None:
    lines = [_line(1, "boom"), *(f"  frame {i}\n" for i in range(5000))]
    [rec] = read_page(_logs(tmp_path, lines), LogFilter(), None, 10).records

    assert rec.detail is not None
    assert len(rec.detail) <= logfile.MAX_DETAIL
    assert rec.truncated


def test_scan_budget_bounds_a_search_without_matches(tmp_path: Path) -> None:
    lines = [_line(i, f"noise {i} " + "y" * 200) for i in range(12_000)]  # ~2,8 MiB
    page = read_page(_logs(tmp_path, lines), LogFilter(query="needle"), None, 50)

    assert page.records == ()
    assert page.scan_limited
    assert page.next_cursor is not None
    assert page.scanned_bytes <= logfile.SCAN_BUDGET + logfile.CHUNK


def test_page_text_is_capped(tmp_path: Path) -> None:
    detail = "".join(f"  frame {j} " + "q " * 20 + "\n" for j in range(100))  # > 4000 karakter
    lines = [_line(i, "z " * 990) + detail for i in range(400)]  # ~6 KB teks per rekaman
    page = read_page(_logs(tmp_path, lines), LogFilter(), None, 200)

    text = sum(len(r.message) + len(r.detail or "") for r in page.records)
    assert text <= logfile.PAGE_TEXT
    assert page.next_cursor is not None


def test_missing_log_is_unavailable_not_created(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    page = read_page(logs, LogFilter(), None, 10)

    assert not page.available
    assert page.records == ()
    assert not logs.exists()


def test_reading_changes_nothing_on_disk(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [_line(i, f"m{i}") for i in range(50)])
    before = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in logs.iterdir()}
    read_page(logs, LogFilter(), None, 10)
    tail = LogTail.start(logs, LogFilter())
    tail.poll()

    assert {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in logs.iterdir()} == before


def test_symlinked_log_is_refused(tmp_path: Path) -> None:
    target = _write(tmp_path / "elsewhere.log", [_line(1, "outside")])
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "taos.log").symlink_to(target)

    page = read_page(tmp_path / "logs", LogFilter(), None, 10)

    assert page.records == ()


# --- tail ----------------------------------------------------------------------------------


def _append(path: Path, lines: list[str]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write("".join(lines))


def test_tail_returns_only_new_records_oldest_first(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [_line(1, "before")])
    tail = LogTail.start(logs, LogFilter())
    _append(logs / "taos.log", [_line(2, "a"), _line(3, "b")])
    batch = tail.poll()

    assert [r.message for r in batch.records] == ["a", "b"]
    assert not batch.dropped
    assert tail.poll().records == ()


def test_tail_reads_rest_of_rotated_file_then_new_file(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [_line(1, "before")])
    tail = LogTail.start(logs, LogFilter())
    _append(logs / "taos.log", [_line(2, "late in old")])
    os.replace(logs / "taos.log", logs / "taos.log.1")
    _write(logs / "taos.log", [_line(3, "new file")])
    batch = tail.poll()

    assert [r.message for r in batch.records] == ["late in old", "new file"]
    assert batch.rotated


def test_tail_skips_to_end_when_too_much_arrived(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [])
    tail = LogTail.start(logs, LogFilter())
    _append(logs / "taos.log", [_line(i, "w" * 500) for i in range(1000)])  # > 256 KiB
    batch = tail.poll()
    _append(logs / "taos.log", [_line(5, "after")])

    assert batch.dropped
    assert batch.records == ()
    assert [r.message for r in tail.poll().records] == ["after"]


def test_tail_caps_records_per_tick(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [])
    tail = LogTail.start(logs, LogFilter())
    _append(logs / "taos.log", [_line(i, "s") for i in range(500)])
    batch = tail.poll()

    assert len(batch.records) <= logfile.TAIL_RECORDS
    assert batch.dropped


def test_tail_applies_filter_and_redaction(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [])
    tail = LogTail.start(logs, LogFilter(min_level=40))
    _append(logs / "taos.log", [_line(1, "info"), _line(2, f"key {API_KEY}", level="ERROR")])
    [rec] = tail.poll().records

    assert API_KEY not in rec.message
    assert rec.level == "ERROR"


def test_tail_without_log_file_waits_for_it(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    tail = LogTail.start(logs, LogFilter())
    assert tail.poll().records == ()
    _write(logs / "taos.log", [_line(1, "first")])

    assert [r.message for r in tail.poll().records] == ["first"]


def test_query_prefilter_skips_parsing_non_matching_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = _logs(tmp_path, [_line(i, f"noise {i}") for i in range(300)] + [_line(5, "needle")])
    parsed: list[bytes] = []
    real = logfile.parse_record

    def counting(raw: bytes, record_id: str) -> logfile.LogRecord:
        parsed.append(raw)
        return real(raw, record_id)

    monkeypatch.setattr(logfile, "parse_record", counting)
    page = read_page(logs, LogFilter(query="NEEDLE"), None, 10)

    assert [r.message for r in page.records] == ["needle"]
    assert len(parsed) == 1  # hanya kandidat yang lolos saringan byte mentah yang diurai


def test_query_still_matches_only_redacted_text_after_prefilter(tmp_path: Path) -> None:
    logs = _logs(tmp_path, [_line(1, f"key {API_KEY}")])

    assert read_page(logs, LogFilter(query=API_KEY[:20]), None, 10).records == ()


def test_fifo_named_like_the_log_does_not_hang(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    os.mkfifo(logs / "taos.log")

    page = read_page(logs, LogFilter(), None, 10)  # O_NONBLOCK + S_ISREG: tidak menunggu penulis

    assert page.records == ()
    assert not page.available


def test_symlinked_logs_directory_is_refused(tmp_path: Path) -> None:
    real = _logs(tmp_path / "real", [_line(1, "outside")])
    (tmp_path / "profile").mkdir()
    (tmp_path / "profile" / "logs").symlink_to(real, target_is_directory=True)

    page = read_page(tmp_path / "profile" / "logs", LogFilter(), None, 10)

    assert page.records == ()
    assert LogTail.start(tmp_path / "profile" / "logs", LogFilter()).poll().records == ()
