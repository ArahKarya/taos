"""GET JSON publik dengan retry untuk sumber data CEX tanpa kunci (Indodax, Tokocrypto).

JSON dibaca dengan `parse_float=Decimal` sehingga angka non-string (mis. OHLC Indodax) tidak pernah
lewat float (aturan #3). Waktu sumber diambil dari header: `Last-Modified` (Indodax menyajikan data
lewat cache CDN, jadi waktu respons bisa lebih baru dari datanya), lalu `Date` dikurangi `Age`.
"""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import cast

import httpx

from taos.llm.retry import RetryPolicy
from taos.marketdata.source import MarketDataError

_TRANSIENT = frozenset({418, 429})
_DETAIL_KEYS = ("msg", "error_description", "error", "message")


def utcnow() -> datetime:
    return datetime.now(UTC)


def dec(value: object, what: str) -> Decimal:
    if isinstance(value, float):  # pragma: no cover - parse_float=Decimal mencegahnya
        raise ValueError(f"{what} arrived as float")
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


@dataclass(frozen=True)
class JsonResponse:
    body: object
    source_ts: datetime
    received_ts: datetime


class JsonGetter:
    """Satu klien HTTP + kebijakan retry; `label` dipakai di pesan galat (tanpa rahasia)."""

    def __init__(
        self,
        label: str,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.label = label
        self._client = client or httpx.Client(timeout=10.0)
        self.clock = clock
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=5)

    def get(self, url: str, params: Mapping[str, str] | None = None) -> JsonResponse:
        last: MarketDataError | None = None
        for attempt in range(1, self._retry.max_attempts + 1):
            try:
                return self._get_once(url, params or {})
            except MarketDataError as error:
                if not error.transient or attempt == self._retry.max_attempts:
                    raise
                last = error
                self._sleep(min(self._retry.max_delay, self._retry.base_delay * 2 ** (attempt - 1)))
        raise last or MarketDataError("unreachable", transient=False)  # pragma: no cover

    def parse[T](self, build: Callable[[], T]) -> T:
        try:
            return build()
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            raise MarketDataError(
                f"malformed response from {self.label}: {exc}", transient=False
            ) from None

    def _get_once(self, url: str, params: Mapping[str, str]) -> JsonResponse:
        try:
            response = self._client.get(url, params=dict(params))
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self.clock()
        if response.status_code != HTTPStatus.OK:
            raise self._status_error(response)
        try:
            body: object = json.loads(response.content, parse_float=Decimal)
        except ValueError:
            raise MarketDataError(
                f"malformed response from {self.label}: not JSON", transient=False
            ) from None
        return JsonResponse(body, source_time(response) or received, received)

    def _status_error(self, response: httpx.Response) -> MarketDataError:
        status = response.status_code
        detail = error_detail(_safe_json(response)) or response.text[:200]
        transient = status in _TRANSIENT or status >= HTTPStatus.INTERNAL_SERVER_ERROR
        message = f"{self.label} returned {status}: {detail}"[:300]
        return MarketDataError(message, transient=transient)


def error_detail(body: object) -> str:
    if not isinstance(body, dict):
        return ""
    data = cast("dict[str, object]", body)
    return next((str(data[key]) for key in _DETAIL_KEYS if data.get(key)), "")


def _safe_json(response: httpx.Response) -> object:
    try:
        return cast("object", response.json())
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
