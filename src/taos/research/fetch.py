"""HTTP riset yang terkendali (docs/06 R12, R17; review keamanan #52).

- Setiap hop (termasuk redirect) dinormalisasi, nama host di-resolve SEKALI, semua alamatnya harus
  global, lalu koneksi dipin ke alamat itu (Host header + SNI tetap nama aslinya). Ini menutup DNS
  rebinding: httpx tidak pernah me-resolve ulang.
- Satu tenggat total per panggilan (semua hop, ulang, dan pembacaan body); body yang menetes
  pelan tidak bisa menahan thread melewati anggaran.
- Body dibaca dengan plafon byte tanpa dekompresi (`Accept-Encoding: identity`), jadi bom gzip tidak
  bisa membengkak di memori. Lewat plafon = gagal, bukan dipotong diam-diam.
- Header rahasia (token, kunci) dibuang saat redirect pindah host.
- Proxy dan variabel lingkungan httpx diabaikan (`trust_env=False`): resolusi tetap di sini.
- `hop_check` opsional dijalankan untuk SETIAP hop sebelum koneksi dibuka (allowlist host kanal
  feed, B53): redirect ke host lain tidak pernah disentuh.
"""

import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

import taos
from taos.research.errors import ResearchError
from taos.research.urls import Resolver, normalize_public_url, public_addresses

USER_AGENT = f"taos-research/{taos.__version__} (+read-only)"
HopCheck = Callable[[str], None]
MAX_REDIRECTS = 5
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_SECRET_HEADERS = ("authorization", "x-subscription-token", "x-api-key", "cookie")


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
        self,
        *,
        client: httpx.Client | None = None,
        resolver: Resolver | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # Tanpa keep-alive: koneksi dipin per IP, jadi koneksi yang diverifikasi untuk host A tidak
        # boleh dipakai ulang untuk host B di IP yang sama (review #52).
        self._client = client or httpx.Client(
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_keepalive_connections=0),
        )
        self._resolver = resolver
        self._clock = clock

    def close(self) -> None:
        self._client.close()

    def check_public(self, host: str) -> None:
        """Host harus resolve ke alamat publik (dipakai sebelum menyerahkan URL ke pihak ketiga)."""
        if self._resolver is None:
            public_addresses(host)
        else:
            public_addresses(host, self._resolver)

    def get(
        self,
        url: str,
        *,
        timeout_s: float,
        max_bytes: int = DEFAULT_MAX_BYTES,
        headers: Mapping[str, str] | None = None,
        hop_check: HopCheck | None = None,
    ) -> Response:
        if timeout_s <= 0:
            raise ResearchError("timeout", "no time left in the research budget")
        end = self._clock() + timeout_s
        try:
            return self._get(url, end, max_bytes, headers, hop_check)
        except _TruncatedError:
            # Satu kali ulang untuk transport terpotong, dalam tenggat yang SAMA (R7).
            try:
                return self._get(url, end, max_bytes, headers, hop_check)
            except _TruncatedError:
                raise ResearchError("upstream_error", "response was cut off twice") from None

    def _get(
        self,
        url: str,
        end: float,
        max_bytes: int,
        headers: Mapping[str, str] | None,
        hop_check: HopCheck | None,
    ) -> Response:
        current = normalize_public_url(url)
        origin = urlsplit(current).hostname
        sent = dict(headers or {})
        for _hop in range(MAX_REDIRECTS + 1):
            current = normalize_public_url(current)
            if hop_check is not None:
                hop_check(current)
            if urlsplit(current).hostname != origin:
                sent = {k: v for k, v in sent.items() if k.lower() not in _SECRET_HEADERS}
            response = self._once(current, end, max_bytes, sent)
            location = response.headers.get("location")
            if response.status in _REDIRECTS and location:
                current = urljoin(current, location)
                continue
            return response
        raise ResearchError("upstream_error", "too many redirects")

    def _remaining(self, end: float) -> float:
        left = end - self._clock()
        if left <= 0:
            raise ResearchError("timeout", "the source did not answer within the time budget")
        return left

    def _once(self, url: str, end: float, max_bytes: int, headers: Mapping[str, str]) -> Response:
        parts = urlsplit(url)
        host = parts.hostname or ""
        address = (
            public_addresses(host) if self._resolver is None
            else public_addresses(host, self._resolver)
        )[0]  # fmt: skip
        pinned = _pin(url, address)
        merged = {
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity",
            **headers,
            "Host": parts.netloc,
        }
        extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
        request = self._client.build_request(
            "GET", pinned, headers=merged, timeout=self._remaining(end), extensions=extensions
        )
        response = self._client.send(request, stream=True)
        try:
            body = self._read(response, end, max_bytes)
        finally:
            response.close()
        return Response(url, response.status_code, dict(response.headers), body)

    def _read(self, response: httpx.Response, end: float, max_bytes: int) -> bytes:
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_raw():
            size += len(chunk)
            if size > max_bytes:
                raise ResearchError("upstream_error", f"response larger than {max_bytes} bytes")
            chunks.append(chunk)
            self._remaining(end)  # body yang menetes pelan tetap dibatasi tenggat total
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > size:
            raise _TruncatedError
        return _decode(b"".join(chunks), response.headers.get("content-encoding", ""), max_bytes)


def _decode(raw: bytes, encoding: str, max_bytes: int) -> bytes:
    """Dekompresi dengan batas keluaran (server yang mengabaikan `identity`)."""
    encoding = encoding.strip().lower()
    if encoding in {"", "identity"}:
        return raw
    if encoding not in {"gzip", "x-gzip", "deflate"}:
        raise ResearchError("upstream_error", f"unsupported content encoding {encoding}")
    wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
    try:
        inflater = zlib.decompressobj(wbits)
        body = inflater.decompress(raw, max_bytes + 1)
    except zlib.error:
        raise ResearchError("upstream_error", "corrupt compressed response") from None
    if len(body) > max_bytes or inflater.unconsumed_tail:
        raise ResearchError("upstream_error", f"response larger than {max_bytes} bytes")
    return body


def _pin(url: str, address: str) -> str:
    """URL yang sama tetapi menunjuk alamat IP yang sudah divalidasi."""
    parts = urlsplit(url)
    host = f"[{address}]" if ":" in address else address
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))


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
