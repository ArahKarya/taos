"""Klien HTTP arsip bulk Binance (`data.binance.vision`): unduh zip + `.CHECKSUM`, verifikasi, buka.

Hanya GET ke satu host tetap (`https`), tanpa mengikuti redirect, tanpa kunci. Setiap unduhan
dibatasi byte-nya selagi mengalir, dan diberi tempo lewat `pace` (jalur laju) agar IP Pi tidak
membebani CDN. Zip hanya dibuka SESUDAH sha256-nya cocok dengan berkas `.CHECKSUM`.
"""

import re
import time
from collections.abc import Callable
from http import HTTPStatus
from typing import Protocol

import httpx

from taos.datahub.archive import MAX_ZIP_BYTES, extract_csv, parse_checksum, verify_checksum
from taos.datahub.errors import ArchiveBanError, ArchiveError, ArchiveNotFoundError
from taos.datahub.names import Month, check_timeframe, venue_symbol

ARCHIVE_BASE_URL = "https://data.binance.vision"
MAX_CHECKSUM_BYTES = 1024
ATTEMPTS = 3
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_RETRYABLE = frozenset({500, 502, 503, 504})
_BAN = frozenset({403, 418, 429})  # CDN/bursa meminta berhenti: tidak diulang, run dihentikan
DOWNLOAD_DEADLINE_S = 120  # tenggat TOTAL per unduhan (bukan per chunk): lambat = ditolak
_MAX_RETRY_AFTER_S = 3 * 24 * 3600


class ArchiveFetcher(Protocol):
    def fetch_csv(self, symbol: str, timeframe: str, period: str, *, daily: bool) -> bytes: ...


def _no_pace() -> None:
    return None


class ArchiveClient:
    def __init__(  # noqa: PLR0913 - injeksi test: klien, tempo, jam, tenggat
        self,
        *,
        base_url: str = ARCHIVE_BASE_URL,
        client: httpx.Client | None = None,
        pace: Callable[[], None] = _no_pace,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        deadline_s: float = DOWNLOAD_DEADLINE_S,
    ) -> None:
        if not base_url.startswith("https://"):
            raise ValueError("archive base url must be https")
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(30.0, read=15.0), follow_redirects=False
        )
        self._pace = pace
        self._sleep = sleep
        self._mono = monotonic
        self._deadline_s = deadline_s

    def url(self, symbol: str, timeframe: str, period: str, *, daily: bool) -> tuple[str, str]:
        """(URL zip, nama berkas dasar) untuk satu periode `YYYY-MM` (bulanan) atau `YYYY-MM-DD`."""
        if daily:
            if not _DAY.fullmatch(period):
                raise ArchiveError("daily period must look like YYYY-MM-DD")
            Month.parse(period[:7])
        else:
            Month.parse(period)
        pair, tf = venue_symbol(symbol), check_timeframe(timeframe)
        name = f"{pair}-{tf}-{period}"
        kind = "daily" if daily else "monthly"
        return f"{self._base}/data/spot/{kind}/klines/{pair}/{tf}/{name}.zip", name

    def fetch_csv(self, symbol: str, timeframe: str, period: str, *, daily: bool) -> bytes:
        url, name = self.url(symbol, timeframe, period, daily=daily)
        digest = parse_checksum(self._get(f"{url}.CHECKSUM", MAX_CHECKSUM_BYTES), f"{name}.zip")
        data = self._get(url, MAX_ZIP_BYTES)
        verify_checksum(data, digest)
        return extract_csv(data, f"{name}.csv")

    def _get(self, url: str, max_bytes: int) -> bytes:
        last: ArchiveError | None = None
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return self._get_once(url, max_bytes)
            except _TransientError as error:
                last = ArchiveError(str(error))
                if attempt < ATTEMPTS:
                    self._sleep(min(10, 2**attempt))
        raise last or ArchiveError("archive download failed")

    def _get_once(self, url: str, max_bytes: int) -> bytes:
        self._pace()
        try:
            with self._client.stream("GET", url) as response:
                status = response.status_code
                if status == HTTPStatus.NOT_FOUND:
                    raise ArchiveNotFoundError("archive not found")
                if status in _BAN:
                    raise ArchiveBanError(
                        f"archive server returned {status}",
                        retry_after_s=_retry_after(response),
                        status=status,
                    )
                if status in _RETRYABLE:
                    raise _TransientError(f"archive server returned {status}")
                if status != HTTPStatus.OK:
                    raise ArchiveError(f"archive server returned {status}")
                body = bytearray()
                started = self._mono()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise ArchiveError("archive download exceeds the size cap")
                    if self._mono() - started > self._deadline_s:
                        raise ArchiveError("archive download exceeded the time limit")
                return bytes(body)
        except httpx.TransportError as exc:
            raise _TransientError(f"network error: {type(exc).__name__}") from None


class _TransientError(Exception):
    """Gagal sementara (jaringan/5xx/429): dicoba ulang dengan jeda."""


def _retry_after(response: httpx.Response) -> int | None:
    raw = response.headers.get("retry-after", "")
    return min(int(raw), _MAX_RETRY_AFTER_S) if raw.isascii() and raw.isdigit() else None
