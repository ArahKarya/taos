"""Basis bersama transport HTTP+JSON: kirim, klasifikasi error, retry, dan sensor kunci API."""

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from http import HTTPStatus
from typing import Any, cast

import httpx

from taos.llm.providers import ProviderProfile
from taos.llm.retry import RetryPolicy, with_retry
from taos.llm.types import (
    CompletionRequest,
    NormalizedResponse,
    PermanentLlmError,
    TransientLlmError,
)
from taos.obs.logging import REDACTED, redact

JsonObject = dict[str, Any]
TRANSIENT_STATUS = frozenset({408, 409, 425, 429, 529})
MAX_ERROR_TEXT = 500


class HttpJsonTransport(ABC):
    """Satu POST JSON per panggilan model. Subkelas hanya mengurus format wire."""

    label = "LLM API"

    def __init__(  # noqa: PLR0913 - semua opsi keyword-only, dipakai untuk injeksi test
        self,
        profile: ProviderProfile,
        *,
        api_key: str,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        timeout_s: float = 120.0,
        retry_policy: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError(f"API key for provider {profile.name!r} is empty")
        self._profile = profile
        self._api_key = api_key
        self._base_url = (base_url or profile.base_url).rstrip("/")
        self._client = client or httpx.Client(timeout=timeout_s)
        self._retry = retry_policy or RetryPolicy()
        self._sleep = sleep

    def __repr__(self) -> str:
        return f"{type(self).__name__}(provider={self._profile.name!r})"

    __str__ = __repr__

    @abstractmethod
    def endpoint(self) -> str: ...

    @abstractmethod
    def headers(self, api_key: str) -> dict[str, str]: ...

    @abstractmethod
    def build_payload(self, request: CompletionRequest) -> JsonObject: ...

    @abstractmethod
    def parse_body(self, body: object) -> NormalizedResponse: ...

    def complete(self, request: CompletionRequest) -> NormalizedResponse:
        payload = self.build_payload(request)
        return with_retry(lambda: self._send(payload), self._retry, sleep=self._sleep)

    def _send(self, payload: JsonObject) -> NormalizedResponse:
        url = f"{self._base_url}{self.endpoint()}"
        try:
            response = self._client.post(url, headers=self.headers(self._api_key), json=payload)
        except httpx.TransportError as exc:
            # `from None`: rantai exception httpx bisa memuat detail request.
            raise TransientLlmError(
                f"network error calling {self.label}: {type(exc).__name__}: {self._scrub(exc)}"
            ) from None
        if response.status_code != HTTPStatus.OK:
            raise self._status_error(response)
        try:
            body: object = response.json()
        except ValueError:
            raise PermanentLlmError(f"malformed response from {self.label}: not JSON") from None
        try:
            return self.parse_body(body)
        except (KeyError, TypeError, ValueError) as exc:
            raise PermanentLlmError(
                f"malformed response from {self.label}: {self._scrub(exc)}"
            ) from None

    def _status_error(self, response: httpx.Response) -> TransientLlmError | PermanentLlmError:
        status = response.status_code
        detail = self._scrub(error_detail(response))
        message = f"{self.label} returned {status}" + (f": {detail}" if detail else "")
        if status in TRANSIENT_STATUS or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return TransientLlmError(message, retry_after=retry_after(response))
        return PermanentLlmError(message, status=status)

    def _scrub(self, value: object) -> str:
        text = str(value).replace(self._api_key, REDACTED)
        return redact(text)[:MAX_ERROR_TEXT]


def error_detail(response: httpx.Response) -> str:
    """Anthropic dan OpenAI sama-sama memakai bentuk `{"error": {"type", "message"}}`."""
    try:
        body: object = response.json()
    except ValueError:
        return response.text[:MAX_ERROR_TEXT]
    if isinstance(body, dict):
        error = cast("dict[str, object]", body).get("error")
        if isinstance(error, dict):
            fields = cast("dict[str, object]", error)
            return f"{fields.get('type', 'error')}: {fields.get('message', '')}"
    return json.dumps(body)[:MAX_ERROR_TEXT] if body else ""


def retry_after(response: httpx.Response) -> float | None:
    header = response.headers.get("retry-after")
    if header is None:
        return None
    try:
        seconds = float(header)
    except ValueError:
        return None  # format tanggal HTTP jarang dipakai; jatuh ke backoff biasa
    return seconds if seconds >= 0 else None


def as_object(value: object, what: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError(f"{what} must be an object")
    return cast("dict[str, object]", value)


def as_list(value: object, what: str) -> list[object]:
    if not isinstance(value, list):
        raise TypeError(f"{what} must be a list")
    return cast("list[object]", value)


def as_str(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a string")
    return value


def as_tokens(raw: dict[str, object], key: str) -> int:
    value = raw.get(key, 0)
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"usage.{key} must be an integer")
    return value
