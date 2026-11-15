"""Arsip bulk data.binance.vision: checksum sha256, zip aman, dan CSV kline (ms atau µs).

Arsip dianggap tidak tepercaya sampai lolos berurutan: (1) sha256 cocok dengan berkas
`.CHECKSUM`, (2) zip berisi TEPAT satu anggota bernama yang diharapkan (tanpa path), ukuran
terbuka dibatasi, (3) setiap baris lolos validasi angka/OHLC/grid/periode. Gagal satu = arsip
dibuang seluruhnya (tidak ada data setengah).

Stempel waktu spot Binance berganti dari milidetik ke MIKRODETIK mulai 2025-01-01; keduanya
dikenali dari besarnya angka (>= 1e14 = mikrodetik) dan dinormalkan ke milidetik.
"""

import csv
import hmac
import io
import re
import zipfile
import zlib
from hashlib import sha256

from taos.datahub.errors import ArchiveError, ChecksumError, DataIntegrityError
from taos.datahub.names import step_ms
from taos.datahub.rows import Row, check_row, check_series, exact_decimal

MAX_ZIP_BYTES = 64 * 1024 * 1024
MAX_CSV_BYTES = 64 * 1024 * 1024
MICROSECOND_FLOOR = 10**14  # ms 1e14 = tahun 5138; µs 1e14 = 1973: tak ada kline di antaranya
_HEX64 = re.compile(r"[0-9a-f]{64}")
_MIN_COLUMNS = 6


def normalize_timestamp(raw: int) -> int:
    """ms atau µs epoch -> ms. µs yang tidak habis dibagi 1000 bukan kline: tolak."""
    if raw < MICROSECOND_FLOOR:
        return raw
    if raw % 1000:
        raise ArchiveError("microsecond timestamp is not a whole millisecond")
    return raw // 1000


def parse_checksum(text: bytes, filename: str) -> str:
    """Digest hex dari isi `.CHECKSUM` (`<sha256>  <nama>`) untuk `filename` yang diharapkan."""
    parts = text.decode("ascii", errors="replace").split()
    if len(parts) < 2 or not _HEX64.fullmatch(parts[0].lower()):
        raise ChecksumError("checksum file is not '<sha256>  <name>'")
    if parts[1].lstrip("*") != filename:
        raise ChecksumError("checksum file names a different archive")
    return parts[0].lower()


def verify_checksum(data: bytes, expected: str) -> None:
    if not hmac.compare_digest(sha256(data).hexdigest(), expected):
        raise ChecksumError("archive sha256 does not match its checksum file")


def extract_csv(zip_bytes: bytes, member: str) -> bytes:
    """Isi satu-satunya anggota `member`; apa pun yang lain menolak seluruh arsip."""
    if len(zip_bytes) > MAX_ZIP_BYTES:
        raise ArchiveError("archive is larger than the size cap")
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            items = archive.infolist()
            if len(items) != 1:
                raise ArchiveError("archive must contain exactly one file")
            info = items[0]
            if info.filename != member or info.is_dir() or info.flag_bits & 0x1:
                raise ArchiveError("archive member is not the expected plain file")
            if info.file_size > MAX_CSV_BYTES:
                raise ArchiveError("archive member is larger than the size cap")
            with archive.open(info) as handle:
                data = handle.read(MAX_CSV_BYTES + 1)  # header ukuran bisa bohong: batasi bacaan
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, OSError):
        raise ArchiveError("archive is not a readable zip") from None
    if len(data) > MAX_CSV_BYTES:
        raise ArchiveError("archive member is larger than the size cap")
    return data


def _row(cells: list[str], line: int) -> Row:
    if len(cells) < _MIN_COLUMNS:
        raise DataIntegrityError(f"row {line}: too few columns")
    try:
        stamp = normalize_timestamp(int(cells[0]))
    except ValueError:
        raise DataIntegrityError(f"row {line}: open time is not an integer") from None
    open_, high, low, close, volume = (exact_decimal(c, f"row {line}") for c in cells[1:6])
    return check_row(Row(stamp, open_, high, low, close, volume))


def parse_klines(data: bytes, timeframe: str, window: tuple[int, int]) -> list[Row]:
    """Baris kline tervalidasi untuk satu periode `window = [mulai, akhir)` ms. Header opsional."""
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise DataIntegrityError("csv is not ASCII") from None
    rows: list[Row] = []
    for line, cells in enumerate(csv.reader(io.StringIO(text)), start=1):
        if not cells:
            continue
        if line == 1 and not cells[0].strip().isdigit():
            continue  # header
        rows.append(_row(cells, line))
    if not rows:
        raise DataIntegrityError("csv has no candles")
    check_series(rows, step_ms(timeframe), window)
    return rows
