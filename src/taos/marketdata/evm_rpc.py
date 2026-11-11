"""Klien JSON-RPC EVM read-only (F7-4): `eth_call`, `eth_gasPrice`, `eth_chainId` dalam batch.

Hanya metode baca yang bisa dikirim (allowlist `READ_ONLY_METHODS`): klien ini tidak pernah
menandatangani atau mengirim transaksi. Satu batch = satu permintaan HTTP, jadi semua tier fee
Uniswap + harga gas + chain id diambil sekaligus (hemat batas laju RPC publik).

Bentuk respons (diamati di https://mainnet.base.org, 2026-11-11): batch dijawab array
`{"jsonrpc","id","result"}` per panggilan, urutan bisa berbeda (dicocokkan lewat `id`);
`eth_call` yang revert -> item `{"error": {"code": 3, "message": "execution reverted"}}`
(tanpa `data`). Revert = jawaban sah ("pool/tier ini tidak bisa"), bukan error transport.

Budget laju (`BASE_RPC_BUDGET`): RPC publik Base tidak memublikasikan angka pasti ("rate limited,
not for production"; tanpa header `x-ratelimit-*` saat diamati), jadi budget sisi klien sengaja
konservatif: 10 permintaan HTTP per 10 s, dibagi jalur feed 6 (boleh menunggu, di-retry) dan
jalur order 4 (di bawah `oms.lock`: tidak pernah menunggu, tidak di-retry; slot habis, 429, atau
error batas laju JSON-RPC = `RateBudgetError`). Penyedia lain bisa menghitung tiap item batch
sebagai satu permintaan; budget ini menghitung permintaan HTTP.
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
from taos.marketdata.dex_budget import DexBudget, LaneExhaustedError, RateLane
from taos.marketdata.dex_quotes import RateBudgetError, utcnow
from taos.marketdata.source import MarketDataError
from taos.marketdata.throttle import with_retry

READ_ONLY_METHODS = frozenset({"eth_call", "eth_gasPrice", "eth_chainId"})
BASE_RPC_BUDGET = DexBudget("Base public RPC", window_s=10.0, feed_calls=6, order_calls=4)
_REVERT_CODE = 3
_RATE_LIMIT_CODES = frozenset({-32005, -32016})  # "limit exceeded" / "over rate limit"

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
    def __init__(
        self,
        url: str,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.url = url
        self._client = client or httpx.Client(timeout=10.0)
        self._clock = clock
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=1, max_delay=10)

    def batch(
        self, calls: Sequence[RpcCall], *, lane: RateLane | None = None, blocking: bool = True
    ) -> tuple[list[RpcResult], datetime]:
        """Semua panggilan dalam satu batch; hasil sesuai urutan `calls`.

        `blocking=False` (jalur order): satu percobaan, tidak pernah tidur.
        """
        refused = [c.method for c in calls if c.method not in READ_ONLY_METHODS]
        if refused or not calls:
            raise MarketDataError(f"refused RPC methods {refused or 'none'}", transient=False)
        payload: list[Json] = [
            {"jsonrpc": "2.0", "id": i, "method": c.method, "params": list(c.params)}
            for i, c in enumerate(calls)
        ]
        return with_retry(lambda: self._send(payload, lane, blocking), self._retry, self._sleep,
                          attempts=None if blocking else 1)  # fmt: skip

    def _send(
        self, payload: list[Json], lane: RateLane | None, blocking: bool
    ) -> tuple[list[RpcResult], datetime]:
        if lane is not None:
            try:
                lane.acquire(blocking=blocking)
            except LaneExhaustedError as exc:
                raise RateBudgetError(str(exc)) from None
        try:
            response = self._client.post(self.url, json=payload)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS and not blocking:
            raise RateBudgetError("EVM RPC returned 429 (rate limited)")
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
        code, message = detail.get("code"), str(detail.get("message", ""))
        if code == _REVERT_CODE or "revert" in message.lower():
            return Reverted(message)
        if code in _RATE_LIMIT_CODES or "rate limit" in message.lower():
            raise RateBudgetError(f"EVM RPC rate limited ({code}): {message}"[:300])
        # Node sibuk, header not found, dsb.: transient (feed mencoba lagi, order menolak).
        raise MarketDataError(f"EVM RPC error {code}: {message}"[:300], transient=True)
    result = item["result"]
    if not isinstance(result, str) or not result.startswith("0x"):
        raise ValueError(f"result is not hex: {result!r}")
    return result
