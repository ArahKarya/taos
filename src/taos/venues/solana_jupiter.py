"""Klien `POST /swap/v1/swap` Jupiter untuk venue Solana live (F7-3, #130). Tanpa kunci.

Jupiter membangun transaksi swap yang BELUM ditandatangani dari quote; yang menandatangani hanya
`taos signer`, yang memeriksa ulang isi transaksi terhadap kebijakannya. Permintaan dibuat sesuai
yang dipin signer: `wrapAndUnwrapSol`, tanpa `feeAccount` (platform fee nol), compute unit
dinamis, dan fee prioritas dibatasi `max_priority_fee_lamports`.

Quote dikirim sebagai teks JSON mentah dari respons quote (tanpa diserialisasi ulang): angka
desimal di dalamnya tidak pernah lewat float (aturan #3).

Kegagalan di sini terjadi SEBELUM penandatanganan, jadi pasti tidak ada swap: jaringan, 429, dan
5xx = `VenueBackoffError` (transient); respons lain yang tidak bisa dipakai = `VenueError`
non-transient.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from http import HTTPStatus
from typing import cast

import httpx

from taos.venues.base import VenueBackoffError, VenueError

SWAP_PATH = "/swap/v1/swap"
# Varian AMM yang tata letaknya dipin signer (docs/signer-solana.md, kebijakan Jupiter v6).
PINNED_DEXES = "Whirlpool,Raydium CLMM,Meteora DLMM"
PRIORITY_LEVEL = "medium"
REQUEST_TIMEOUT_S = 10.0

Json = dict[str, object]


@dataclass(frozen=True)
class BuiltSwap:
    transaction: str  # base64 VersionedTransaction tanpa tanda tangan
    last_valid_block_height: int


class JupiterSwapBuilder:
    def __init__(
        self,
        base_url: str,
        *,
        max_priority_fee_lamports: int,
        client: httpx.Client | None = None,
        slot: Callable[[], None] = lambda: None,
    ) -> None:
        if max_priority_fee_lamports < 0:
            raise ValueError("max_priority_fee_lamports must be >= 0")
        self._url = base_url.rstrip("/") + SWAP_PATH
        self._max_fee = max_priority_fee_lamports
        self._client = client or httpx.Client(timeout=REQUEST_TIMEOUT_S)
        self._slot = slot

    def request_body(self, raw_quote: str, user_public_key: str) -> str:
        priority: object = (
            {"priorityLevelWithMaxLamports": {"maxLamports": self._max_fee,
                                              "priorityLevel": PRIORITY_LEVEL}}
            if self._max_fee > 0 else 0
        )  # fmt: skip
        rest = json.dumps(
            {
                "userPublicKey": user_public_key,
                "wrapAndUnwrapSol": True,
                "dynamicComputeUnitLimit": True,
                "prioritizationFeeLamports": priority,
            },
            separators=(",", ":"),
        )
        return '{"quoteResponse":' + raw_quote + "," + rest[1:]

    def build(self, raw_quote: str, user_public_key: str) -> BuiltSwap:
        self._slot()  # RateBudgetError diterjemahkan pemanggil (venue)
        body = self.request_body(raw_quote, user_public_key)
        try:
            response = self._client.post(
                self._url, content=body, headers={"Content-Type": "application/json"}
            )
        except httpx.TransportError as exc:
            raise VenueBackoffError(f"Jupiter swap request failed: {type(exc).__name__}") from None
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            raise VenueBackoffError(f"Jupiter swap returned {status}; no swap was built")
        if status != HTTPStatus.OK:
            raise VenueError(f"Jupiter swap returned {status}: {response.text[:200]}",
                             transient=False)  # fmt: skip
        return _parse(response.content)


def _parse(content: bytes) -> BuiltSwap:
    try:
        body = json.loads(content, parse_float=Decimal)
    except ValueError:
        raise VenueError("Jupiter swap response is not JSON", transient=False) from None
    if not isinstance(body, dict):
        raise VenueError("Jupiter swap response is not an object", transient=False)
    data = cast("Json", body)
    tx, height = data.get("swapTransaction"), data.get("lastValidBlockHeight")
    if data.get("simulationError") is not None:
        raise VenueError(f"Jupiter swap simulation failed: {data['simulationError']}"[:300],
                         transient=False)  # fmt: skip
    if not isinstance(tx, str) or not tx:
        raise VenueError("Jupiter swap response has no swapTransaction", transient=False)
    if not isinstance(height, int) or isinstance(height, bool) or height <= 0:
        raise VenueError("Jupiter swap response has no lastValidBlockHeight", transient=False)
    return BuiltSwap(tx, height)
