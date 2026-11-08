"""HTTP riset yang terkendali (docs/06 R12, R17).

- Setiap hop (termasuk redirect) dinormalisasi dan nama host-nya harus resolve ke alamat global.
- Respons dibaca dengan plafon byte; lewat plafon = gagal, bukan dipotong diam-diam.
- Content-Length lebih besar dari yang diterima = transport terpotong, diulang sekali saja (R7).
- User-Agent eksplisit; parameter selalu di-encode sebagai query string.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

import taos
from taos.research.errors import ResearchError
from taos.research.urls import Resolver, ensure_resolves_public, normalize_public_url

USER_AGENT = f"taos-research/{taos.__version__} (+read-only)"
MAX_REDIRECTS = 5
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
_REDIRECTS = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    headers: Mapping[str, str]
    body: bytes

    def text(self) -> str:
        charset = "utf-8"
        content_type = self.headers.get("content-type", "")
        if "charset=" in content_type:
            charset = content_type.split("charset=", 1)[1].split(";", 1)[0].strip() or charset
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class _TruncatedError(Exception):
    pass


class Fetcher:
    def __init__(
        self, *, client: httpx.Client | None = None, resolver: Resolver | None = None
    ) -> None:
        self._client = client or httpx.Client(follow_redirects=False)
        self._resolver = resolver

    def close(self) -> None:
        self._client.close()

    def get(
        self,
        url: str,
        *,
        timeout_s: float,
        max_bytes: int = DEFAULT_MAX_BYTES,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        if timeout_s <= 0:
            raise ResearchError("timeout", "no time left in the research budget")
        try:
            return self._get(url, timeout_s, max_bytes, headers)
        except _TruncatedError:
            # Satu kali ulang untuk transport terpotong, dalam anggaran yang sama (R7).
            try:
                return self._get(url, timeout_s, max_bytes, headers)
            except _TruncatedError:
                raise ResearchError("upstream_error", "response was cut off twice") from None

    def _get(
        self, url: str, timeout_s: float, max_bytes: int, headers: Mapping[str, str] | None
    ) -> Response:
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            current = self._checked(current)
            response = self._once(current, timeout_s, max_bytes, headers)
            location = response.headers.get("location")
            if response.status in _REDIRECTS and location:
                current = urljoin(current, location)
                continue
            return response
        raise ResearchError("upstream_error", "too many redirects")

    def _checked(self, url: str) -> str:
        normalized = normalize_public_url(url)
        host = urlsplit(normalized).hostname or ""
        if self._resolver is None:
            ensure_resolves_public(host)
        else:
            ensure_resolves_public(host, self._resolver)
        return normalized

    def _once(
        self, url: str, timeout_s: float, max_bytes: int, headers: Mapping[str, str] | None
    ) -> Response:
        merged = {"User-Agent": USER_AGENT, **(headers or {})}
        with self._client.stream("GET", url, headers=merged, timeout=timeout_s) as response:
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise ResearchError("upstream_error", f"response larger than {max_bytes} bytes")
                chunks.append(chunk)
            declared = response.headers.get("content-length")
            encoded = response.headers.get("content-encoding")
            if declared and not encoded and declared.isdigit() and int(declared) > size:
                raise _TruncatedError
            return Response(
                str(response.url), response.status_code, dict(response.headers), b"".join(chunks)
            )


def check_status(response: Response) -> None:
    """Petakan status HTTP ke kode terpadu; 403 hanya 'rate_limited' bila ada bukti kuota (R6)."""
    status = response.status
    if 200 <= status < 300:
        return
    if status == 404:
        raise ResearchError("not_found", "HTTP 404")
    retry = response.headers.get("retry-after")
    wait = int(retry) if retry and retry.isdigit() else None
    if status == 429:
        raise ResearchError("rate_limited", "HTTP 429", retry_after_s=wait)
    if status == 403 and response.headers.get("x-ratelimit-remaining") == "0":
        raise ResearchError("rate_limited", "HTTP 403 with quota exhausted", retry_after_s=wait)
    if status == 401:
        raise ResearchError("setup_required", "HTTP 401: the API key is missing or invalid")
    raise ResearchError("upstream_error", f"HTTP {status}")
