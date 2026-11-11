"""Klien JSON-RPC EVM read-only (F7-4): `eth_call`, `eth_gasPrice`, `eth_chainId`, `eth_getCode`.

Hanya metode baca yang bisa dikirim (allowlist `READ_ONLY_METHODS`): klien ini tidak pernah
menandatangani atau mengirim transaksi. Satu batch = satu permintaan HTTP berisi beberapa item.

Bentuk respons (diamati di https://mainnet.base.org, 2026-11-11): batch dijawab array
`{"jsonrpc","id","result"}` per item, urutan bisa berbeda (dicocokkan lewat `id`; jumlah dan id
harus persis sama dengan permintaan); `eth_call` yang revert -> item
`{"error": {"code": 3, "message": "execution reverted"}}` (tanpa `data`). Revert = jawaban sah
("pool/tier ini tidak bisa"), bukan error transport.

Batas laju (diukur review #136): RPC publik Base membatasi ~25 ITEM JSON-RPC per detik per IP;
tiap item batch dihitung sendiri. Di atas batas, item dijawab
`{"code": -32007, "message": "25/second request limit reached"}`, atau seluruh permintaan dijawab
HTTP 429 dengan SATU objek JSON (bukan array). Semua bentuk batas laju (kode -32005/-32007/-32016,
pesan "rate limit"/"request limit", HTTP 429, objek error tunggal) = `RateBudgetError`: jalur order
gagal cepat, jalur feed mencoba lagi. Satu item yang kena batas laju menggagalkan SELURUH batch
(tier yang tersisa tidak dipilih seolah tier lain revert).

`BASE_RPC_BUDGET`: 20 item / 1 s (ruang aman 20% di bawah 25/s), jalur feed 10 + order 10; bobot
satu permintaan = jumlah itemnya. Proses lain di IP yang sama (mis. dua profil Base, atau alat
lain) berbagi batas penyedia yang sama tetapi tidak budget sisi klien ini: jalankan satu profil
Base per IP. Jangan menaruh kunci API di `rpc_url` (URL bisa muncul di log/error).
"""

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from http import HTTPStatus
from typing import NoReturn, cast

import httpx

from taos.llm.retry import RetryPolicy
from taos.marketdata.dex_budget import DexBudget, LaneExhaustedError, RateLane
from taos.marketdata.dex_quotes import RateBudgetError, utcnow
from taos.marketdata.source import MarketDataError
from taos.marketdata.throttle import with_retry

READ_ONLY_METHODS = frozenset({"eth_call", "eth_gasPrice", "eth_chainId", "eth_getCode"})
BASE_RPC_BUDGET = DexBudget("Base public RPC", window_s=1.0, feed_calls=10, order_calls=10,
                            unit="JSON-RPC items")  # fmt: skip
_REVERT_CODE = 3
# -32005 "limit exceeded", -32007 "25/second request limit reached", -32016 "over rate limit".
_RATE_LIMIT_CODES = frozenset({-32005, -32007, -32016})
_RATE_LIMIT_TEXT = ("rate limit", "request limit")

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

        `blocking=False` (jalur order): satu percobaan, tidak pernah tidur. Bobot di jalur =
        jumlah item.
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
                lane.acquire(blocking=blocking, weight=len(payload))
            except LaneExhaustedError as exc:
                raise RateBudgetError(str(exc)) from None
        try:
            response = self._client.post(self.url, json=payload)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise RateBudgetError(f"EVM RPC returned 429 (rate limited): {response.text[:120]}")
        if status != HTTPStatus.OK:
            raise MarketDataError(f"EVM RPC returned {status}: {response.text[:200]}"[:300],
                                  transient=status >= 500)  # fmt: skip
        try:
            body = json.loads(response.content, parse_float=Decimal)
            return _results(body, len(payload)), received
        except (ValueError, KeyError, TypeError) as exc:
            raise MarketDataError(f"malformed EVM RPC response: {exc}", transient=False) from None


def _results(body: object, count: int) -> list[RpcResult]:
    if isinstance(body, dict):
        # Satu objek untuk seluruh batch: error tingkat permintaan (mis. batas laju).
        whole = cast("Json", body)
        if whole.get("error") is None:
            raise TypeError("batch response is an object without an error")
        _raise_error(cast("Json", whole["error"]))
    if not isinstance(body, list):
        raise TypeError("batch response is not an array")
    items = [cast("Json", raw) for raw in cast("list[object]", body)]
    ids = [item["id"] for item in items]
    if len(items) != count or len(set(map(str, ids))) != count:
        raise ValueError(f"batch response has {len(items)} items / duplicate ids for {count}")
    # Batas laju di item mana pun menggagalkan seluruh batch, sebelum revert dipertimbangkan.
    for item in items:
        error = item.get("error")
        if error is not None and _is_rate_limit(cast("Json", error)):
            _raise_error(cast("Json", error))
    by_id = {item["id"]: _item(item) for item in items}
    if sorted(by_id, key=str) != sorted(range(count), key=str):
        raise ValueError("batch response ids do not match the request")
    return [by_id[i] for i in range(count)]


def _is_rate_limit(detail: Json) -> bool:
    message = str(detail.get("message", "")).lower()
    return detail.get("code") in _RATE_LIMIT_CODES or any(t in message for t in _RATE_LIMIT_TEXT)


def _raise_error(detail: Json) -> NoReturn:
    code, message = detail.get("code"), str(detail.get("message", ""))
    if _is_rate_limit(detail):
        raise RateBudgetError(f"EVM RPC rate limited ({code}): {message}"[:300])
    # Node sibuk, header not found, dsb.: transient (feed mencoba lagi, order menolak).
    raise MarketDataError(f"EVM RPC error {code}: {message}"[:300], transient=True)


def _item(item: Json) -> RpcResult:
    error = item.get("error")
    if error is not None:
        detail = cast("Json", error)
        if detail.get("code") == _REVERT_CODE or "revert" in str(detail.get("message", "")).lower():
            return Reverted(str(detail.get("message", "")))
        _raise_error(detail)
    result = item["result"]
    if not isinstance(result, str) or not result.startswith("0x"):
        raise ValueError(f"result is not hex: {result!r}")
    return result
