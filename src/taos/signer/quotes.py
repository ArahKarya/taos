"""Quote acuan milik signer (review #133 H2): `min_out` tidak lagi hanya klaim klien.

Signer meminta quote Jupiter sendiri (API publik, hanya baca) untuk swap yang sama dan menolak
transaksi yang `min_out`-nya di bawah quote itu dikurangi `signer.max_slippage_bps`. Semua
kegagalan (jaringan, status, isi, ukuran, tenggat total) = tolak. Quote diminta SEBELUM lock global
signer diambil (review L2), jadi API yang lambat tidak menahan permintaan lain.
"""

import re
from typing import Protocol, cast

import httpx

from taos.signer.httpbound import BoundedHttpError, fetch_json

_DIGITS = re.compile(r"[0-9]{1,20}")
# Jawaban quote Jupiter beberapa KB; lebih dari ini dianggap tidak wajar.
MAX_QUOTE_BYTES = 128 * 1024


class ReferenceQuoteError(Exception):
    """Quote acuan tidak tersedia atau tidak terbaca."""


class ReferenceQuotes(Protocol):
    def reference_out(self, input_mint: str, output_mint: str, in_amount: int) -> int: ...


class JupiterReferenceQuotes:
    def __init__(
        self,
        url: str,
        *,
        timeout_s: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = url
        self._timeout_s = timeout_s
        self._client = httpx.Client(timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._client.close()

    def reference_out(self, input_mint: str, output_mint: str, in_amount: int) -> int:
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": str(in_amount),
            "swapMode": "ExactIn",
            "slippageBps": "0",
        }
        try:
            body = fetch_json(
                self._client,
                "GET",
                self._url,
                timeout_s=self._timeout_s,
                max_bytes=MAX_QUOTE_BYTES,
                params=params,
            )
        except BoundedHttpError as exc:
            raise ReferenceQuoteError(f"reference quote unavailable: {exc}") from None
        return _out_amount(body, input_mint, output_mint, in_amount)


def _out_amount(body: object, input_mint: str, output_mint: str, amount: int) -> int:
    if not isinstance(body, dict):
        raise ReferenceQuoteError("reference quote unavailable: unreadable body")
    quote = cast("dict[str, object]", body)
    fields = {key: quote.get(key) for key in ("inputMint", "outputMint", "inAmount", "outAmount")}
    if fields["inputMint"] != input_mint or fields["outputMint"] != output_mint:
        raise ReferenceQuoteError("reference quote unavailable: quote is for other mints")
    if fields["inAmount"] != str(amount):
        raise ReferenceQuoteError("reference quote unavailable: quote is for another amount")
    out = fields["outAmount"]
    if not isinstance(out, str) or not _DIGITS.fullmatch(out):
        raise ReferenceQuoteError("reference quote unavailable: outAmount is not an integer")
    return int(out)
