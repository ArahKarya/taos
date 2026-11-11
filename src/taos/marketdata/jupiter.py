"""Data pasar DEX Solana dari API quote publik Jupiter (F7-1, B42). Tanpa kunci.

Endpoint: `GET https://lite-api.jup.ag/swap/v1/quote` (inputMint, outputMint, amount dalam unit
terkecil, swapMode ExactIn/ExactOut, slippageBps). Jumlah di respons berupa string unit terkecil
dan dikonversi eksak ke `Decimal`; `priceImpactPct` adalah PECAHAN (0.0168 = 1.68%, diverifikasi
dengan quote 200k SOL pada 2026-11-11). JSON dibaca dengan `parse_float=Decimal` (aturan #3).

Harga, book sintetis, dua jalur budget laju, cache dan stempel waktu, candle acuan: lihat
`taos.marketdata.dex_quotes` (dipakai bersama Uniswap v3 EVM). Budget Jupiter gratis (~5
permintaan / 10 s per IP): jalur feed 3, jalur order 2 (`jupiter_budget.py`). Validasi config
memastikan kebutuhan feed muat: satu simbol per venue, `quote_ttl_s` >= 10, book satu level.

Selisih USDT/USDC acuan candle diabaikan (keduanya stablecoin dolar); harga eksekusi selalu dari
Jupiter.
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
from taos.marketdata.dex_budget import LaneExhaustedError, RateLane
from taos.marketdata.dex_quotes import (
    CandleSource,
    LadderSettings,
    QuoteLadderSource,
    RateBudgetError,
    ReferenceSource,
    SourceTiming,
    SwapQuote,
    UnknownSymbolError,
    utcnow,
)
from taos.marketdata.jupiter_budget import JUPITER_BUDGET
from taos.marketdata.source import MarketDataError
from taos.marketdata.throttle import with_retry

__all__ = [
    "CandleSource",
    "JupiterQuoteSource",
    "JupiterSettings",
    "LiveSwapQuote",
    "RateBudgetError",
    "ReferenceSource",
    "SwapQuote",
    "UnknownSymbolError",
]

DEFAULT_BASE_URL = "https://lite-api.jup.ag"
QUOTE_PATH = "/swap/v1/quote"
VENUE = "jupiter"
_HUNDRED = Decimal(100)

Json = dict[str, object]


@dataclass(frozen=True)
class JupiterSettings(LadderSettings):
    slippage_bps: int = 50


@dataclass(frozen=True)
class LiveSwapQuote:
    """Quote ExactIn untuk swap live (F7-3): body mentah diteruskan apa adanya ke `/swap`.

    `raw` adalah teks JSON respons, bukan dict: angka seperti `timeTaken` tidak boleh melewati
    float atau berubah bentuk saat diserialisasi ulang (aturan #3)."""

    quote: SwapQuote
    raw: str
    in_units: int
    min_out_units: int  # `otherAmountThreshold`: batas yang dipakai route dan konteks signer


class JupiterQuoteSource(QuoteLadderSource):
    venue = VENUE
    label = "Jupiter"
    native_name = "SOL"

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        tokens: Mapping[str, Token],
        reference: ReferenceSource,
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
        super().__init__(tokens, reference, settings or JupiterSettings(), budget=JUPITER_BUDGET,
                         native_id=NATIVE_SOL_MINT,
                         timing=SourceTiming(clock, sleep, monotonic))  # fmt: skip
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)
        self._retry = retry or RetryPolicy(max_attempts=3, base_delay=1, max_delay=10)

    def sol_price(self) -> Decimal:
        """Harga SOL dalam dolar dari pasar acuan (bid), untuk menilai fee jaringan."""
        return self.native_price()

    def cached_sol_price(self) -> Decimal | None:
        """`sol_price` dari cache saja (dihangatkan jalur feed); aman di bawah `oms.lock` (B56)."""
        return self.cached_native_price()

    # --- swap live (F7-3): jalur order, tidak pernah menunggu --------------------------------

    def live_swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, dexes: str
    ) -> LiveSwapQuote:
        """Quote ExactIn untuk swap live lewat jalur order (satu percobaan, tanpa tidur), AMM
        dipin `dexes`. Tanpa platform fee: signer menolak route berfee (docs/signer-solana.md)."""
        source, target = self.tokens[input_symbol], self.tokens[output_symbol]
        units = source.to_units(amount)
        if units <= 0:
            raise MarketDataError("swap amount is below one on-chain unit", transient=False)
        params = {"inputMint": source.mint, "outputMint": target.mint, "amount": str(units),
                  "swapMode": "ExactIn", "slippageBps": str(self.settings.slippage_bps),
                  "dexes": dexes}  # fmt: skip
        self.order_slot()
        body, received, raw = self._get_raw(params)
        try:
            return _live(source, target, body, received, raw, units=units)
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
            raise MarketDataError(
                f"malformed response from Jupiter: {exc}", transient=False
            ) from None

    def order_slot(self) -> None:
        """Satu slot jalur order (mis. untuk POST `/swap`); habis = `RateBudgetError`, tanpa
        menunggu (jalur order dipanggil di bawah `oms.lock`)."""
        try:
            self._order_lane.acquire(blocking=False)
        except LaneExhaustedError as exc:
            raise RateBudgetError(str(exc)) from None

    def _get_raw(self, params: dict[str, str]) -> tuple[Json, datetime, str]:
        try:
            response = self._client.get(f"{self._base_url}{QUOTE_PATH}", params=params)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise RateBudgetError("Jupiter returned 429 (rate limited)")
        if status != HTTPStatus.OK:
            raise MarketDataError(f"Jupiter returned {status}: {_detail(response)}"[:300],
                                  transient=status >= HTTPStatus.INTERNAL_SERVER_ERROR)  # fmt: skip
        try:
            body = json.loads(response.content, parse_float=Decimal)
        except ValueError:
            raise MarketDataError("malformed response from Jupiter: not JSON",
                                  transient=False) from None  # fmt: skip
        return cast("Json", body), self._clock(), response.text

    def _swap_quote(  # noqa: PLR0913 - satu permintaan quote: arah, jumlah, jalur
        self,
        input_symbol: str,
        output_symbol: str,
        amount: Decimal,
        *,
        exact_out: bool = False,
        lane: RateLane,
        blocking: bool,
    ) -> SwapQuote:
        source, target = self.tokens[input_symbol], self.tokens[output_symbol]
        units = (target if exact_out else source).to_units(amount)
        if units <= 0:
            raise MarketDataError("swap amount is below one on-chain unit", transient=False)
        params = {"inputMint": source.mint, "outputMint": target.mint, "amount": str(units),
                  "swapMode": "ExactOut" if exact_out else "ExactIn",
                  "slippageBps": str(self.settings.slippage_bps)}  # fmt: skip
        # Jalur non-blocking (di bawah oms.lock) tidak pernah tidur: satu percobaan saja.
        body, received = with_retry(
            lambda: self._get_once(params, lane=lane, blocking=blocking), self._retry,
            self._sleep, attempts=None if blocking else 1,
        )  # fmt: skip
        try:
            return _swap(source, target, body, received)
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
            raise MarketDataError(
                f"malformed response from Jupiter: {exc}", transient=False
            ) from None

    def _get_once(
        self, params: dict[str, str], *, lane: RateLane, blocking: bool
    ) -> tuple[Json, datetime]:
        try:
            lane.acquire(blocking=blocking)
        except LaneExhaustedError as exc:
            raise RateBudgetError(str(exc)) from None
        try:
            response = self._client.get(f"{self._base_url}{QUOTE_PATH}", params=params)
        except httpx.TransportError as exc:
            raise MarketDataError(f"network error: {type(exc).__name__}", transient=True) from None
        received = self._clock()
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS and not blocking:
            raise RateBudgetError("Jupiter returned 429 (rate limited)")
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


def _live(  # noqa: PLR0913 - satu respons quote dan permintaannya
    source: Token, target: Token, body: Json, received: datetime, raw: str, *, units: int
) -> LiveSwapQuote:
    quote = _swap(source, target, body, received)
    if body.get("swapMode") != "ExactIn" or _units(body["inAmount"], "inAmount") != units:
        raise ValueError("live quote is not ExactIn for the requested amount")
    if body.get("platformFee") is not None:
        raise ValueError("live quote carries a platform fee")
    threshold = _units(body["otherAmountThreshold"], "otherAmountThreshold")
    return LiveSwapQuote(quote, raw, units, threshold)
