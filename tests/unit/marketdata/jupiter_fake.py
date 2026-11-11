"""Tiruan API quote Jupiter (`/swap/v1/quote`) untuk test, tanpa jaringan.

Bentuk payload dicocokkan dengan respons lite-api.jup.ag nyata (2026-11-11, SOL->USDC): jumlah
berupa string unit terkecil, `priceImpactPct` berupa string pecahan (0.0168 = 1.68%),
`slippageBps` int, plus `routePlan` dan field lain yang diabaikan TAOS. Error rute: HTTP 400
`{"error": ..., "errorCode": ...}`.

Model harga: satu harga tengah `price` (USDC per SOL) dan price impact linear terhadap notional
(`impact_per_quote` per 1 USDC), sehingga ukuran besar mendapat harga lebih buruk.
"""

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

import httpx

D = Decimal
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
JUP_MINT = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
DECIMALS = {SOL_MINT: 9, USDC_MINT: 6, JUP_MINT: 6}

# Respons nyata (dipangkas) dari GET lite-api.jup.ag/swap/v1/quote 1 SOL -> USDC, 2026-11-11.
LIVE_SOL_TO_USDC: dict[str, object] = {
    "inputMint": SOL_MINT, "inAmount": "1000000000", "outputMint": USDC_MINT,
    "outAmount": "83301817", "otherAmountThreshold": "82885308", "swapMode": "ExactIn",
    "slippageBps": 50, "platformFee": None, "priceImpactPct": "0.0000487441125278732457910414",
    "routePlan": [{"swapInfo": {"ammKey": "FJnaiidSLXFweWkgbinxEHRykVHsnkzDcYbNDR3RF5LN",
                                "label": "BisonFi", "inputMint": SOL_MINT,
                                "outputMint": USDC_MINT, "inAmount": "1000000000",
                                "outAmount": "83301817"}, "percent": 100, "bps": None}],
    "contextSlot": 468011826, "timeTaken": 0.000994641, "swapUsdValue": "83.2642261943012",
}  # fmt: skip


def _units(amount: Decimal, mint: str, rounding: str) -> int:
    return int(amount.scaleb(DECIMALS[mint]).to_integral_value(rounding=rounding))


@dataclass
class FakeJupiter:
    price: Decimal = Decimal("83.30")
    impact_per_quote: Decimal = Decimal("0.000001")
    statuses: list[int] = field(default_factory=list[int])  # status berikutnya (sekali pakai)
    requests: list[httpx.Request] = field(default_factory=list[httpx.Request])
    network_down: bool = False
    exact_out_drift: int = 0  # unit tambahan di outAmount ExactOut (review L1: jumlah tidak cocok)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.network_down:
            raise httpx.ReadTimeout("slow", request=request)
        if self.statuses:
            status = self.statuses.pop(0)
            return httpx.Response(status, json={"error": "rate limited", "errorCode": "X"})
        params = request.url.params
        if request.url.path != "/swap/v1/quote":
            return httpx.Response(404, json={"error": "not found"})
        if params["inputMint"] == params["outputMint"]:
            return httpx.Response(400, json={"error": "Input and output mints are not allowed"
                                             " to be equal", "errorCode": "CIRCULAR"})  # fmt: skip
        return httpx.Response(200, json=self._quote(params))

    def _quote(self, params: httpx.QueryParams) -> dict[str, object]:
        source, target = params["inputMint"], params["outputMint"]
        amount, mode = int(params["amount"]), params.get("swapMode", "ExactIn")
        if mode == "ExactOut":
            base = D(amount).scaleb(-DECIMALS[target])
            notional = base * self.price
            impact = notional * self.impact_per_quote
            in_units = _units(notional * (1 + impact), source, ROUND_CEILING)
            out_units = amount + self.exact_out_drift
        else:
            value = D(amount).scaleb(-DECIMALS[source])
            selling = source != USDC_MINT  # token selain USDC dihargai `price` (cukup untuk test)
            notional = value * self.price if selling else value
            impact = notional * self.impact_per_quote
            received = notional * (1 - impact)
            out = received if selling else received / self.price
            in_units, out_units = amount, _units(out, target, ROUND_FLOOR)
        return {**LIVE_SOL_TO_USDC, "inputMint": source, "outputMint": target,
                "inAmount": str(in_units), "outAmount": str(out_units), "swapMode": mode,
                "slippageBps": int(params.get("slippageBps", "50")),
                "priceImpactPct": str(impact)}  # fmt: skip

    def calls(self) -> int:
        return len(self.requests)
