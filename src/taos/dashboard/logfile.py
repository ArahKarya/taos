"""Pembaca `<profil>/logs/taos.log` untuk layar Logs (U2, B59): hanya-baca, terbatas, ber-redaksi.

Sumbernya berkas log milik `taos run` sendiri (`obs.logging`: `taos.log` + cadangan rotasi
`taos.log.1..5`), bukan journald: dashboard berjalan sebagai user `taos` yang sama, jadi tidak ada
hak baru. Berkas dibuka `O_RDONLY | O_NOFOLLOW` dan dibaca dengan `pread`: dashboard tidak pernah
membuat, memotong, atau merotasi log.

Halaman dibaca MUNDUR dari posisi cursor `(inode, offset)`. Inode bertahan saat
`RotatingFileHandler` mengganti nama `taos.log` -> `taos.log.1`, jadi cursor tetap sah setelah
rotasi. Setiap permintaan dibatasi anggaran pindai (byte dibaca), jumlah rekaman, dan total teks;
setiap pesan lewat redaksi yang sama dengan API lain sebelum keluar dari proses.
"""

import contextlib
import errno
import itertools
import os
import re
import stat
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from taos.dashboard.apijson import iso, safe_clip
from taos.obs.logging import DEFAULT_BACKUP_COUNT

LOG_NAME = "taos.log"
MAX_MESSAGE = 2000
MAX_DETAIL = 4000
_RAW_FACTOR = 4  # teks mentah dipotong (aman) di 4x batas keluaran sebelum redaksi
CHUNK = 64 * 1024
SCAN_BUDGET = 1024 * 1024
MAX_RECORD_BYTES = 256 * 1024  # baris tanpa header sepanjang ini = satu rekaman yatim
PAGE_TEXT = 512 * 1024
TAIL_RECORDS = 200
TAIL_BYTES = 256 * 1024

LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40, "critical": 50}
_LEVEL_NAMES = "DEBUG|INFO|WARNING|ERROR|CRITICAL"
_STAMP = rb"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} (?:" + _LEVEL_NAMES.encode() + rb") "
_HEADER_START = re.compile(rb"(?<=\n)" + _STAMP)
_HEADER_AT_ZERO = re.compile(_STAMP)
_HEADER = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) (" + _LEVEL_NAMES + r") (\S+) \[([^\]]*)\] ?(.*)$"
)


@dataclass(frozen=True)
class LogFilter:
    min_level: int | None = None
    source: str | None = None  # prefiks nama logger
    query: str | None = None  # substring (tanpa beda besar-kecil) dari teks TERSENSOR

    def may_match_raw(self, raw: bytes) -> bool:
        """Saringan murah atas byte mentah SEBELUM urai+redaksi (review M4). Redaksi hanya
        menghapus teks, jadi teks tersensor yang cocok pasti cocok juga di byte mentah; pencocokan
        akhir tetap atas teks tersensor (`matches`). Konsekuensi: `q` yang memuat `***` tidak
        pernah cocok."""
        if self.query is None or not self.query.isascii():
            return True
        return self.query.lower().encode("ascii") in raw.lower()

    def matches(self, record: "LogRecord") -> bool:
        if self.min_level is not None and (
            record.level is None or LEVELS[record.level.lower()] < self.min_level
        ):
            return False
        if self.source is not None:
            name = record.logger or ""
            if name != self.source and not name.startswith(self.source + "."):
                return False
        if self.query is not None:
            haystack = f"{record.message}\n{record.detail or ''}".lower()
            return self.query.lower() in haystack
        return True


@dataclass(frozen=True)
class LogRecord:
    id: str
    ts: datetime | None
    level: str | None
    logger: str | None
    session: str | None
    message: str
    detail: str | None
    truncated: bool

    def json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "ts": iso(self.ts),
            "level": self.level,
            "logger": self.logger,
            "session": self.session,
            "message": self.message,
            "detail": self.detail,
            "truncated": self.truncated,
        }

    @property
    def text_size(self) -> int:
        return len(self.message) + len(self.detail or "")


def _stamp(text: str) -> datetime | None:
    try:
        # Formatter logging memakai waktu lokal tanpa zona; penulis dan dashboard satu host.
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S,%f").astimezone(UTC)
    except ValueError:
        return None


def parse_record(raw: bytes, record_id: str) -> LogRecord:
    """Satu rekaman = baris header + baris lanjutan (traceback)."""
    text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
    first, _, rest = text.partition("\n")
    found = _HEADER.match(first.rstrip("\r"))
    if found is None:
        ts, level, logger_name, session, message = None, None, None, None, first
    else:
        stamp, level, logger_name, session_raw, message = found.groups()
        ts = _stamp(stamp)
        session = None if session_raw in {"", "-"} else session_raw
    raw_message = _RAW_FACTOR * MAX_MESSAGE
    message_out, cut = safe_clip(message, raw_limit=raw_message, limit=MAX_MESSAGE)
    detail_out, detail_cut = None, False
    if rest.strip():
        raw_detail = _RAW_FACTOR * MAX_DETAIL
        detail_out, detail_cut = safe_clip(rest, raw_limit=raw_detail, limit=MAX_DETAIL)
    safe_logger = (
        None if logger_name is None else safe_clip(logger_name, raw_limit=256, limit=128)[0]
    )
    safe_session = None if session is None else safe_clip(session, raw_limit=256, limit=128)[0]
    return LogRecord(record_id, ts, level, safe_logger, safe_session, message_out, detail_out,
                     cut or detail_cut)  # fmt: skip


def header_starts(buf: bytes, *, at_line_start: bool) -> list[int]:
    starts = [m.start() for m in _HEADER_START.finditer(buf)]
    if at_line_start and _HEADER_AT_ZERO.match(buf):
        starts.insert(0, 0)
    return starts


# --- berkas --------------------------------------------------------------------------------


@dataclass(frozen=True)
class LogFile:
    fd: int
    ino: int
    size: int


_MISSING = {errno.ENOENT, errno.ELOOP, errno.EACCES, errno.ENOTDIR, errno.ENXIO}
# O_NONBLOCK: FIFO bernama `taos.log` tidak boleh membuat open() menunggu penulis (review L1).
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_DIR_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_DIRECTORY


def open_log(name: str, dir_fd: int) -> LogFile | None:
    """Buka berkas biasa hanya-baca relatif ke folder log; symlink, berkas hilang, FIFO, atau
    bukan berkas biasa = None."""
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in _MISSING:
            return None
        raise
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        return None
    return LogFile(fd, info.st_ino, info.st_size)


def log_names() -> list[str]:
    """Terbaru dulu: `taos.log`, lalu cadangan rotasi `taos.log.1..N`."""
    return [LOG_NAME, *(f"{LOG_NAME}.{i}" for i in range(1, DEFAULT_BACKUP_COUNT + 1))]


@contextlib.contextmanager
def opened_logs(logs_dir: Path) -> Generator[list[LogFile | None]]:
    """Folder log dibuka `O_DIRECTORY|O_NOFOLLOW` (symlink folder ditolak, review L2), lalu tiap
    berkas dibuka relatif terhadap fd folder itu: tidak ada jalan pintas lewat path."""
    try:
        dir_fd = os.open(logs_dir, _DIR_FLAGS)
    except OSError as exc:
        if exc.errno in _MISSING:
            yield [None] * len(log_names())
            return
        raise
    files: list[LogFile | None] = []
    try:
        files = [open_log(name, dir_fd) for name in log_names()]
        yield files
    finally:
        for item in files:
            if item is not None:
                os.close(item.fd)
        os.close(dir_fd)


# --- baca mundur ---------------------------------------------------------------------------


@dataclass
class Budget:
    left: int

    def take(self, wanted: int) -> int:
        size = min(wanted, self.left)
        self.left -= size
        return size


class BackwardReader:
    """Rekaman dari `end` ke awal berkas, terbaru dulu. `position` = batas atas byte yang belum
    dikembalikan (cursor halaman berikutnya)."""

    def __init__(self, log: LogFile, end: int, budget: Budget) -> None:
        self._log = log
        self._budget = budget
        self._start = min(end, log.size)  # offset berkas dari awal `_buf`
        self._buf = b""
        self._starts: list[int] = []
        self.position = self._start
        self.exhausted = False  # anggaran habis sebelum awal berkas

    def next(self) -> tuple[int, bytes] | None:
        while not self._starts:
            if not self._fill():
                return None
        begin = self._starts.pop()
        raw = self._buf[begin:]
        self._buf = self._buf[:begin]
        self.position = self._start + begin
        return self.position, raw

    def _fill(self) -> bool:
        """Tambah satu potongan di depan `_buf`; False = awal berkas atau anggaran habis."""
        if self._start == 0:
            if not self._buf:
                return False
            self._starts = [0]  # baris yatim di awal berkas
            return True
        if len(self._buf) >= MAX_RECORD_BYTES:
            self._starts = [0]  # baris raksasa tanpa header: dikembalikan sebagai satu rekaman
            return True
        size = self._budget.take(min(CHUNK, self._start))
        if size == 0:
            self.exhausted = True
            return False
        self._start -= size
        self._buf = os.pread(self._log.fd, size, self._start) + self._buf
        # Header di tepi potongan hanya sah bila byte sebelumnya newline.
        self._starts = header_starts(self._buf, at_line_start=self._at_line_start())
        return True

    def _at_line_start(self) -> bool:
        return self._start == 0 or os.pread(self._log.fd, 1, self._start - 1) == b"\n"


@dataclass(frozen=True)
class LogPage:
    records: tuple[LogRecord, ...]
    next_cursor: tuple[int, int] | None
    available: bool
    scanned_bytes: int
    scan_limited: bool
    cursor_expired: bool


def _start_point(
    files: list[LogFile | None], cursor: tuple[int, int] | None
) -> tuple[int, int] | None:
    if cursor is None:
        first = files[0]
        return (0, first.size) if first is not None else None
    for index, item in enumerate(files):
        if item is not None and item.ino == cursor[0]:
            return index, cursor[1]
    return None


@dataclass
class _Collector:
    flt: LogFilter
    limit: int
    records: list[LogRecord]
    text: int = 0

    def add(self, record: LogRecord) -> bool:
        """False = halaman penuh (jumlah atau total teks); rekaman ini tidak dimasukkan."""
        if not self.flt.matches(record):
            return True
        if len(self.records) >= self.limit or self.text + record.text_size > PAGE_TEXT:
            return False
        self.records.append(record)
        self.text += record.text_size
        return True


def _scan(
    files: list[LogFile | None], start: tuple[int, int], collector: _Collector, budget: Budget
) -> tuple[tuple[int, int] | None, bool]:
    """(cursor berikutnya, anggaran habis?)."""
    index, end = start
    for position in range(index, len(files)):
        log = files[position]
        if log is None:
            continue
        reader = BackwardReader(log, end if position == index else log.size, budget)
        while (item := reader.next()) is not None:
            offset, raw = item
            if not collector.flt.may_match_raw(raw):
                continue
            if not collector.add(parse_record(raw, f"{log.ino}-{offset}")):
                return (log.ino, offset + len(raw)), False
        if reader.exhausted:
            return (log.ino, reader.position), True
    return None, False


def read_page(
    logs_dir: Path, flt: LogFilter, cursor: tuple[int, int] | None, limit: int
) -> LogPage:
    with opened_logs(logs_dir) as files:
        available = files[0] is not None
        start = _start_point(files, cursor) if available or cursor is not None else None
        if start is None:
            expired = cursor is not None
            return LogPage((), None, available, 0, False, expired)
        budget = Budget(SCAN_BUDGET)
        collector = _Collector(flt, limit, [])
        next_cursor, limited = _scan(files, start, collector, budget)
        return LogPage(
            records=tuple(collector.records),
            next_cursor=next_cursor,
            available=available,
            scanned_bytes=SCAN_BUDGET - budget.left,
            scan_limited=limited,
            cursor_expired=False,
        )


# --- tail ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class TailBatch:
    records: tuple[LogRecord, ...]
    dropped: bool
    rotated: bool


def forward_records(log: LogFile, start: int, end: int) -> tuple[list[tuple[int, bytes]], int]:
    """Rekaman lengkap di `[start, end)`: hanya sampai baris terakhir yang berakhir newline."""
    data = os.pread(log.fd, end - start, start) if end > start else b""
    complete = data.rfind(b"\n") + 1
    data = data[:complete]
    starts = header_starts(data, at_line_start=True) if data else []
    if data and (not starts or starts[0] != 0):
        starts.insert(0, 0)  # baris lanjutan di awal potongan: rekaman yatim
    bounds = [*starts, len(data)]
    items = [(start + a, data[a:b]) for a, b in itertools.pairwise(bounds) if b > a]
    return items, start + complete


class LogTail:
    """Ekor `taos.log` untuk stream SSE: rekaman baru sejak poll sebelumnya, terlama dulu."""

    def __init__(self, logs_dir: Path, flt: LogFilter, ino: int | None, offset: int) -> None:
        self._dir = logs_dir
        self._flt = flt
        self._ino = ino
        self._offset = offset

    @classmethod
    def start(cls, logs_dir: Path, flt: LogFilter) -> "LogTail":
        with opened_logs(logs_dir) as files:
            current = files[0]
            if current is None:
                return cls(logs_dir, flt, None, 0)
            return cls(logs_dir, flt, current.ino, current.size)

    def poll(self) -> TailBatch:
        with opened_logs(self._dir) as files:
            current = files[0]
            if current is None:
                return TailBatch((), dropped=False, rotated=False)
            items: list[tuple[int, int, bytes]] = []
            rotated, dropped = False, False
            if self._ino != current.ino or current.size < self._offset:
                rotated = self._ino is not None
                old = next((f for f in files[1:] if f is not None and f.ino == self._ino), None)
                if old is not None:
                    dropped = self._read(old, items)
                self._ino, self._offset = current.ino, 0
            dropped = self._read(current, items) or dropped
        return self._batch(items, dropped=dropped, rotated=rotated)

    def _read(self, log: LogFile, items: list[tuple[int, int, bytes]]) -> bool:
        """Tambah rekaman baru berkas ini; True = terlalu banyak, ekor melompat ke akhir."""
        used = sum(len(raw) for _ino, _off, raw in items)
        if log.size - self._offset + used > TAIL_BYTES:
            self._offset = log.size
            return True
        found, self._offset = forward_records(log, self._offset, log.size)
        items.extend((log.ino, offset, raw) for offset, raw in found)
        return False

    def _batch(
        self, items: list[tuple[int, int, bytes]], *, dropped: bool, rotated: bool
    ) -> TailBatch:
        records = [
            parse_record(raw, f"{ino}-{offset}")
            for ino, offset, raw in items
            if self._flt.may_match_raw(raw)
        ]
        kept = [r for r in records if self._flt.matches(r)]
        if len(kept) > TAIL_RECORDS:
            kept, dropped = kept[:TAIL_RECORDS], True
        return TailBatch(tuple(kept), dropped=dropped, rotated=rotated)
