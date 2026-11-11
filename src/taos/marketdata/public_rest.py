"""HTTP bersama untuk sumber data REST publik CEX (Bybit, OKX, Indodax, Tokocrypto; B50).

Satu tempat untuk perilaku yang harus sama di semua bursa:
- JSON dibaca dengan `parse_float=Decimal`, jadi angka tidak pernah lewat float (aturan #3);
- 429 dan 5xx dianggap sementara dan diulang dengan backoff; `Retry-After` dihormati;
- 403/451 bukan sementara: itu blokir wilayah/jaringan atau ban IP karena terlalu sering. TAOS
  tidak mengakalinya; operator yang mengatur jalur jaringan (B19);
- pembatas laju sisi klien menjaga jeda minimum antarpermintaan, karena feed harga dan feed
  guardian memanggil sumber yang sama dari dua thread;
- waktu sumber dari header (`get_timed`): `Last-Modified`, lalu `Date` dikurangi `Age`. Indodax
  menyajikan data lewat cache CDN, jadi waktu respons bisa lebih baru dari datanya.
"""

import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from http import HTTPStatus

import httpx

from taos.llm.retry import RetryPolicy
from taos.marketdata.source import MarketDataError

_BLOCKED = frozenset({HTTPStatus.FORBIDDEN, HTTPStatus.UNAVAILABLE_FOR_LEGAL_REASONS})
_MAX_RETRY_AFTER_S = 10.0

Json = dict[str, object]


def utcnow() -> datetime:
    return datetime.now(UTC)


def dec(value: object, what: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{what} is not a decimal: {value!r}") from None
    if not parsed.is_finite():
        raise ValueError(f"{what} is not finite")
    return parsed


def plain(value: Decimal) -> Decimal:
    """Tanpa nol berlebih, tetapi tanpa eksponen positif: tick IDR `1000` tetap `1000`.

    `Decimal("1000").normalize()` menjadi `1E+3`, dan hasil pembulatan ke tick itu ikut tampil
    sebagai `1.335059E+9` di pesan, tool, dan notifikasi. Nilainya sama, tetapi angka rupiah besar
    harus terbaca utuh.
    """
    normalized = value.normalize()
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 0:
        return normalized.quantize(Decimal(1))
    return normalized


def from_ms(value: object) -> datetime:
    return datetime.fromtimestamp(int(str(value)) / 1000, tz=UTC)


def to_ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def split_symbol(symbol: str) -> tuple[str, str]:
    base, sep, quote = symbol.partition("/")
    if not sep or not base or not quote or ":" in quote:
        raise ValueError(f"symbol must look like BASE/QUOTE, got {symbol!r}")
    return base.upper(), quote.upper()


class RateLimiter:
    """Jeda minimum antarpermintaan (thread-safe). Konservatif di bawah batas resmi bursa."""

    def __init__(
        self,
        min_interval_s: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = min_interval_s
        self._monotonic = monotonic
        self._sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self._monotonic()
            wait = self._next - now
            if wait > 0:
                self._sleep(wait)
                now += wait
            self._next = now + self._interval


@dataclass(frozen=True)
class RestSettings:
    label: str  # nama bursa untuk pesan error, mis. "Bybit"
    base_url: str
    min_interval_s: float
    # Membuka envelope bursa ({retCode, result} / {code, data}); boleh melempar `retryable(...)`
    # untuk kode "terlalu sering" yang datang dengan HTTP 200.
    unwrap: Callable[[object], object]


class PublicRest:
    """GET JSON dengan retry, pembatas laju, dan klasifikasi error `MarketDataError`."""

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        settings: RestSettings,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.label = settings.label
        self._unwrap = settings.unwrap
        self._base_url = settings.base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)
        self._clock = clock
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=5)
        self._limiter = limiter or RateLimiter(settings.min_interval_s, sleep=sleep)

    def now(self) -> datetime:
        return self._clock()

    def get(self, path: str, params: Mapping[str, str]) -> tuple[object, datetime]:
        """Isi envelope JSON (angka sebagai Decimal) dan waktu terima."""
        body, _source, received = self.get_timed(path, params)
        return body, received

    def get_timed(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> tuple[object, datetime, datetime]:
        """Seperti `get`, plus waktu sumber dari header (waktu terima bila tidak ada)."""
        params = params or {}
        last: MarketDataError | None = None
        for attempt in range(1, self._retry.max_attempts + 1):
            try:
                return self._get_once(path, params)
            except _RetryableError as error:
                last = error.error
                if attempt == self._retry.max_attempts:
                    break
                self._sleep(error.retry_after or self._backoff(attempt))
        raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover

    def parse[T](self, build: Callable[[], T]) -> T:
        try:
            return build()
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise MarketDataError(
                f"malformed response from {self.label}: {exc}", transient=False
            ) from None

    def _backoff(self, attempt: int) -> float:
        return min(self._retry.max_delay, self._retry.base_delay * 2 ** (attempt - 1))

    def _get_once(self, path: str, params: Mapping[str, str]) -> tuple[object, datetime, datetime]:
        self._limiter.acquire()
        try:
            response = self._client.get(f"{self._base_url}{path}", params=dict(params))
        except httpx.TransportError as exc:
            error = MarketDataError(f"{self.label} network error: {type(exc).__name__}",
                                    transient=True)  # fmt: skip
            raise _RetryableError(error, None) from None
        received = self._clock()
        if response.status_code != HTTPStatus.OK:
            raise self._status_error(response)
        try:
            body: object = json.loads(response.content, parse_float=Decimal)
        except ValueError:
            raise MarketDataError(
                f"malformed response from {self.label}: not JSON", transient=False
            ) from None
        source = source_time(response) or received
        return self.parse(lambda: self._unwrap(body)), source, received

    def _status_error(self, response: httpx.Response) -> Exception:
        status = response.status_code
        if status in _BLOCKED:
            return MarketDataError(
                f"{self.label} returned {status}: access denied (region block or IP rate-limit"
                " ban). TAOS does not work around this; fix the network path or wait (B19)",
                transient=False,
            )
        detail = response.text[:200]
        error = MarketDataError(f"{self.label} returned {status}: {detail}"[:300], transient=True)
        if status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return _RetryableError(error, _retry_after(response))
        return MarketDataError(error.args[0], transient=False)


class _RetryableError(Exception):
    def __init__(self, error: MarketDataError, retry_after: float | None) -> None:
        super().__init__(str(error))
        self.error = error
        self.retry_after = retry_after


def retryable(message: str) -> Exception:
    """Error envelope bursa yang berarti 'terlalu sering' (mis. kode di body HTTP 200)."""
    return _RetryableError(MarketDataError(message, transient=True), None)


def _retry_after(response: httpx.Response) -> float | None:
    header = response.headers.get("retry-after")
    if header is None:
        return None
    try:
        return min(max(float(header), 0.0), _MAX_RETRY_AFTER_S)
    except ValueError:
        return None


def source_time(response: httpx.Response) -> datetime | None:
    modified = _header_time(response, "last-modified")
    if modified is not None:
        return modified
    date = _header_time(response, "date")
    if date is None:
        return None
    age = response.headers.get("age", "0")
    return date - timedelta(seconds=int(age)) if age.isdigit() else date


def _header_time(response: httpx.Response, name: str) -> datetime | None:
    header = response.headers.get(name)
    if not header:
        return None
    try:
        return parsedate_to_datetime(header).astimezone(UTC)
    except (TypeError, ValueError):
        return None
