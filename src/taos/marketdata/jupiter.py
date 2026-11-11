"""Data pasar DEX Solana dari API quote publik Jupiter (F7-1, B42). Tanpa kunci.

Endpoint: `GET https://lite-api.jup.ag/swap/v1/quote` (inputMint, outputMint, amount dalam unit
terkecil, swapMode ExactIn/ExactOut, slippageBps). Jumlah di respons berupa string unit terkecil
dan dikonversi eksak ke `Decimal`; `priceImpactPct` adalah PECAHAN (0.0168 = 1.68%, diverifikasi
dengan quote 200k SOL pada 2026-11-11). JSON dibaca dengan `parse_float=Decimal` (aturan #3).

Harga, book sintetis, cache, dan candle acuan: lihat `taos.marketdata.dex_quotes` (dipakai
bersama Uniswap v3 EVM). Selisih USDT/USDC acuan candle diabaikan (keduanya stablecoin dolar).

Batas laju (budget): lite-api gratis membatasi ~5 permintaan per 10 detik per IP (header
`x-ratelimit-*`, diamati 2026-11-11). Satu level = 2 permintaan. Quote di-cache `quote_ttl`
(default 5 s), jadi feed harga + feed guardian bersama hanya ~2 permintaan / 5 s per simbol;
book (level tambahan) hanya diambil saat Risk Engine butuh, dan fill paper 1 permintaan per
order. Pembatas laju sisi klien (jendela geser) menahan permintaan sebelum kena 429; 429/5xx
tetap dicoba ulang dengan backoff. Satu simbol per profil DEX adalah ukuran yang aman.
"""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from typing import cast

import httpx

from taos.domain.onchain import NATIVE_SOL_MINT, Token
from taos.llm.retry import RetryPolicy
from taos.marketdata.dex_quotes import (
    CandleSource,
    LadderSettings,
    QuoteLadderSource,
    SwapQuote,
    UnknownSymbolError,
    utcnow,
)
from taos.marketdata.source import MarketDataError
from taos.marketdata.throttle import RateLimiter, with_retry

__all__ = ["JupiterQuoteSource", "JupiterSettings", "SwapQuote", "UnknownSymbolError"]

DEFAULT_BASE_URL = "https://lite-api.jup.ag"
QUOTE_PATH = "/swap/v1/quote"
VENUE = "jupiter"
RATE_LIMIT_CALLS = 5
RATE_LIMIT_WINDOW_S = 10.0
_HUNDRED = Decimal(100)

Json = dict[str, object]


@dataclass(frozen=True)
class JupiterSettings(LadderSettings):
    slippage_bps: int = 50


class JupiterQuoteSource(QuoteLadderSource):
    venue = VENUE

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        tokens: Mapping[str, Token],
        reference: CandleSource,
        *,
        settings: JupiterSettings | None = None,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.settings: JupiterSettings
        super().__init__(tokens, reference, settings or JupiterSettings(), clock, NATIVE_SOL_MINT)
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)
        self._sleep = sleep
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=1, max_delay=10)
        self._limiter = RateLimiter(RATE_LIMIT_CALLS, RATE_LIMIT_WINDOW_S, monotonic, sleep)

    def swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, exact_out: bool = False
    ) -> SwapQuote:
        """Quote segar (tanpa cache) untuk satu swap. `amount` = input (ExactIn) atau output."""
        source, target = self.tokens[input_symbol], self.tokens[output_symbol]
        units = (target if exact_out else source).to_units(amount)
        if units <= 0:
            raise MarketDataError("swap amount is below one on-chain unit", transient=False)
        params = {"inputMint": source.mint, "outputMint": target.mint, "amount": str(units),
                  "swapMode": "ExactOut" if exact_out else "ExactIn",
                  "slippageBps": str(self.settings.slippage_bps)}  # fmt: skip
        with self._lock:
            body, received = with_retry(lambda: self._get_once(params), self._retry, self._sleep)
        try:
            return _swap(source, target, body, received)
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
            raise MarketDataError(
                f"malformed response from Jupiter: {exc}", transient=False
            ) from None

    def _get_once(self, params: dict[str, str]) -> tuple[Json, datetime]:
        self._limiter.acquire()
        try:
            response = self._client.get(f"{self._base_url}{QUOTE_PATH}", params=params)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status != HTTPStatus.OK:
            transient = status == HTTPStatus.TOO_MANY_REQUESTS or status >= 500
            raise MarketDataError(f"Jupiter returned {status}: {_detail(response)}"[:300],
                                  transient=transient)  # fmt: skip
        try:
            return cast("Json", json.loads(response.content, parse_float=Decimal)), received
        except ValueError:
            raise MarketDataError("malformed response from Jupiter: not JSON",
                                  transient=False) from None  # fmt: skip


def _detail(response: httpx.Response) -> str:
    try:
        body = cast("Json", response.json())
    except ValueError:
        return response.text[:200]
    return str(body.get("errorCode") or body.get("error") or "")


def _units(value: object, what: str) -> int:
    text = str(value)
    if not text.isdigit():
        raise ValueError(f"{what} is not an integer amount: {value!r}")
    return int(text)


def _swap(source: Token, target: Token, body: Json, received: datetime) -> SwapQuote:
    if body["inputMint"] != source.mint or body["outputMint"] != target.mint:
        raise ValueError("quote mints do not match the request")
    impact = Decimal(str(body["priceImpactPct"]))
    if not impact.is_finite():
        raise ValueError("priceImpactPct is not finite")
    return SwapQuote(source, target, source.from_units(_units(body["inAmount"], "inAmount")),
                     target.from_units(_units(body["outAmount"], "outAmount")),
                     abs(impact) * _HUNDRED, received)  # fmt: skip
