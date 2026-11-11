"""Klien JSON-RPC EVM read-only (F7-4): `eth_call`, `eth_gasPrice`, `eth_chainId` dalam batch.

Hanya metode baca yang bisa dikirim (allowlist `READ_ONLY_METHODS`): klien ini tidak pernah
menandatangani atau mengirim transaksi. Satu batch = satu permintaan HTTP, jadi semua tier fee
Uniswap + harga gas + chain id diambil sekaligus (hemat batas laju RPC publik).

Bentuk respons (diamati di https://mainnet.base.org, 2026-11-11): batch dijawab array
`{"jsonrpc","id","result"}` per panggilan, urutan bisa berbeda (dicocokkan lewat `id`);
`eth_call` yang revert -> item `{"error": {"code": 3, "message": "execution reverted"}}`
(tanpa `data`). Revert = jawaban sah ("pool/tier ini tidak bisa"), bukan error transport.

Batas laju RPC publik Base tidak dipublikasikan sebagai angka pasti ("rate limited, not for
production"), jadi pembatas sisi klien konservatif: 10 permintaan HTTP per 10 detik. 429/5xx dan
error JSON-RPC selain revert dicoba ulang dengan backoff; setelah itu gagal (fail-closed).
"""

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from http import HTTPStatus
from typing import cast

import httpx

from taos.llm.retry import RetryPolicy
from taos.marketdata.dex_quotes import utcnow
from taos.marketdata.source import MarketDataError
from taos.marketdata.throttle import RateLimiter, with_retry

READ_ONLY_METHODS = frozenset({"eth_call", "eth_gasPrice", "eth_chainId"})
RATE_LIMIT_CALLS = 10
RATE_LIMIT_WINDOW_S = 10.0
_REVERT_CODE = 3

Json = dict[str, object]


@dataclass(frozen=True)
class RpcCall:
    method: str
    params: tuple[object, ...] = ()


@dataclass(frozen=True)
class Reverted:
    """`eth_call` revert: jawaban sah dari node (mis. pool tidak ada di tier ini)."""

    message: str


RpcResult = str | Reverted


def hex_quantity(value: RpcResult, what: str) -> int:
    """Kuantitas JSON-RPC (`0x...` hex) -> int. Revert/format lain = respons rusak."""
    if isinstance(value, Reverted) or not value.startswith("0x") or len(value) < 3:
        raise ValueError(f"{what} is not a hex quantity: {value!r}")
    return int(value[2:], 16)


class EvmRpcClient:
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        url: str,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.url = url
        self._client = client or httpx.Client(timeout=10.0)
        self._clock = clock
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=1, max_delay=10)
        self._limiter = RateLimiter(RATE_LIMIT_CALLS, RATE_LIMIT_WINDOW_S, monotonic, sleep)

    def batch(self, calls: Sequence[RpcCall]) -> tuple[list[RpcResult], datetime]:
        """Kirim semua panggilan dalam satu batch; hasil sesuai urutan `calls`."""
        refused = [c.method for c in calls if c.method not in READ_ONLY_METHODS]
        if refused or not calls:
            raise MarketDataError(f"refused RPC methods {refused or 'none'}", transient=False)
        payload: list[Json] = [
            {"jsonrpc": "2.0", "id": i, "method": c.method, "params": list(c.params)}
            for i, c in enumerate(calls)
        ]
        return with_retry(lambda: self._send(payload), self._retry, self._sleep)

    def _send(self, payload: list[Json]) -> tuple[list[RpcResult], datetime]:
        self._limiter.acquire()
        try:
            response = self._client.post(self.url, json=payload)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status != HTTPStatus.OK:
            transient = status == HTTPStatus.TOO_MANY_REQUESTS or status >= 500
            raise MarketDataError(f"EVM RPC returned {status}: {response.text[:200]}"[:300],
                                  transient=transient)  # fmt: skip
        try:
            body = json.loads(response.content, parse_float=Decimal)
            return _results(body, len(payload)), received
        except (ValueError, KeyError, TypeError) as exc:
            raise MarketDataError(f"malformed EVM RPC response: {exc}", transient=False) from None


def _results(body: object, count: int) -> list[RpcResult]:
    if not isinstance(body, list):
        raise TypeError("batch response is not an array")
    by_id: dict[object, RpcResult] = {}
    for raw in cast("list[object]", body):
        item = cast("Json", raw)
        by_id[item["id"]] = _item(item)
    if sorted(by_id, key=str) != sorted(range(count), key=str):
        raise ValueError("batch response ids do not match the request")
    return [by_id[i] for i in range(count)]


def _item(item: Json) -> RpcResult:
    error = item.get("error")
    if error is not None:
        detail = cast("Json", error)
        message = str(detail.get("message", ""))
        if detail.get("code") == _REVERT_CODE or "revert" in message.lower():
            return Reverted(message)
        # Batas laju di dalam batch (-32005/-32016), node sibuk, dsb.: coba lagi lalu tolak.
        raise MarketDataError(f"EVM RPC error {detail.get('code')}: {message}"[:300],
                              transient=True)  # fmt: skip
    result = item["result"]
    if not isinstance(result, str) or not result.startswith("0x"):
        raise ValueError(f"result is not hex: {result!r}")
    return result
