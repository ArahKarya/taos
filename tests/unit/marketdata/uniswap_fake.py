"""Tiruan RPC JSON-RPC Base + Uniswap v3 QuoterV2 untuk test, tanpa jaringan.

Bentuk dicocokkan dengan https://mainnet.base.org nyata (read-only, 2026-11-11):
- batch POST -> array `{"jsonrpc":"2.0","id":N,"result":"0x..."}` (fake membalik urutannya,
  supaya pencocokan lewat `id` teruji);
- `eth_chainId` -> "0x2105" (8453), `eth_gasPrice` -> "0x5b8d80" (6_000_000 wei);
- `eth_call` QuoterV2 -> 4 word ABI (amount, sqrtPriceX96After, ticksCrossed, gasEstimate);
- tier tanpa pool -> item `{"error": {"code": 3, "message": "execution reverted"}}`;
- batas laju (diukur review #136, ~25 item/s): item
  `{"error": {"code": -32007, "message": "25/second request limit reached"}}`, atau HTTP 429 dengan
  SATU objek JSON (bukan array);
- `eth_getCode` kontrak -> bytecode (tidak kosong), alamat tanpa kontrak -> "0x";
  `decimals()` (0x313ce567) -> satu word.

Model harga: per tier fee satu harga tengah (USDC per token; semua token non-USDC memakai harga
itu), fee pool tier dibebankan ke harga, dan price impact linear terhadap notional
(`impact_per_quote` per 1 USDC), seperti fake Jupiter.
"""

import json
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

import httpx

D = Decimal
QUOTER = "0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a"
WETH = "0x4200000000000000000000000000000000000006"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
CBBTC = "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf"
DECIMALS = {WETH.lower(): 18, USDC.lower(): 6, CBBTC.lower(): 8}
IN_SELECTOR = "c6a5026a"
OUT_SELECTOR = "bd21704a"

# eth_call nyata: quoteExactInputSingle(WETH, USDC, 1e18, fee 500, 0) di Base, 2026-11-11.
LIVE_EXACT_IN_CALLDATA = (
    "0xc6a5026a"
    "0000000000000000000000004200000000000000000000000000000000000006"
    "000000000000000000000000833589fcd6edb6e08f4c7c32d4f71b54bda02913"
    "0000000000000000000000000000000000000000000000000de0b6b3a7640000"
    "00000000000000000000000000000000000000000000000000000000000001f4"
    "0000000000000000000000000000000000000000000000000000000000000000"
)
LIVE_EXACT_IN_RESULT = (
    "0x000000000000000000000000000000000000000000000000000000007b0fd990"
    "00000000000000000000000000000000000000000002fa7d99411fe5bed545d9"
    "0000000000000000000000000000000000000000000000000000000000000001"
    "0000000000000000000000000000000000000000000000000000000000013ed3"
)
LIVE_SQRT_PRICE = 0x2FA7D99411FE5BED545D9


def _word(value: int) -> str:
    return format(value, "064x")


@dataclass
class FakeBaseRpc:
    tiers: dict[int, Decimal] = field(default_factory=lambda: {500: D(2000), 3000: D(1995)})
    impact_per_quote: Decimal = Decimal("0.000001")
    gas_price: int = 6_000_000
    gas_estimate: int = 81_619
    chain_id: int = 8453
    charge_fee: bool = True  # False: harga tier = harga efektif (angka test mudah dihitung)
    statuses: list[int] = field(default_factory=list[int])  # status HTTP berikutnya (sekali)
    rpc_errors: list[int] = field(default_factory=list[int])  # kode error JSON-RPC berikutnya
    limited_items: set[int] = field(default_factory=set[int])  # id item batch berikutnya: -32007
    whole_error: dict[str, object] | None = None  # 200 dengan satu objek error (sekali)
    decimals: dict[str, int] = field(default_factory=dict[str, int])  # override decimals()
    no_code: set[str] = field(default_factory=set[str])  # alamat (huruf kecil) tanpa kontrak
    requests: list[list[dict[str, object]]] = field(default_factory=list[list[dict[str, object]]])

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        batch = json.loads(request.content)
        self.requests.append(batch)
        if self.statuses:
            status = self.statuses.pop(0)
            return httpx.Response(status, json={"jsonrpc": "2.0", "id": None, "error": {
                "code": -32007, "message": "25/second request limit reached"}})  # fmt: skip
        if self.whole_error is not None:
            body, self.whole_error = self.whole_error, None
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": None, "error": body})
        if self.limited_items:
            limited, self.limited_items = self.limited_items, set[int]()
            return httpx.Response(200, json=[
                {"jsonrpc": "2.0", "id": c["id"], "error": {
                    "code": -32007, "message": "25/second request limit reached"}}
                if c["id"] in limited else self._answer(c) for c in batch
            ])  # fmt: skip
        if self.rpc_errors:
            code = self.rpc_errors.pop(0)
            return httpx.Response(200, json=[
                {"jsonrpc": "2.0", "id": c["id"], "error": {"code": code, "message": "busy"}}
                for c in batch
            ])  # fmt: skip
        return httpx.Response(200, json=[self._answer(c) for c in reversed(batch)])

    def _answer(self, call: dict[str, object]) -> dict[str, object]:
        method, ident = call["method"], call["id"]
        if method == "eth_chainId":
            return {"jsonrpc": "2.0", "id": ident, "result": hex(self.chain_id)}
        if method == "eth_gasPrice":
            return {"jsonrpc": "2.0", "id": ident, "result": hex(self.gas_price)}
        params = call["params"]
        assert isinstance(params, list)
        if method == "eth_getCode":
            address = str(params[0]).lower()
            known = address in DECIMALS or address == QUOTER.lower()
            code = "0x6080604052" if known and address not in self.no_code else "0x"
            return {"jsonrpc": "2.0", "id": ident, "result": code}
        assert method == "eth_call", method
        target = params[0]
        assert isinstance(target, dict)
        if target["data"] == "0x313ce567":
            address = str(target["to"]).lower()
            value = self.decimals.get(address, DECIMALS[address])
            return {"jsonrpc": "2.0", "id": ident, "result": "0x" + _word(value)}
        assert target["to"] == QUOTER
        amount = self._quote(str(target["data"]))
        if amount is None:
            return {"jsonrpc": "2.0", "id": ident,
                    "error": {"code": 3, "message": "execution reverted"}}  # fmt: skip
        result = "0x" + _word(amount) + _word(LIVE_SQRT_PRICE) + _word(1) + _word(
            self.gas_estimate)  # fmt: skip
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def _quote(self, data: str) -> int | None:
        body = data[2:]
        head, words = body[:8], [int(body[8 + i * 64 : 8 + (i + 1) * 64], 16) for i in range(5)]
        token_in, token_out = f"0x{words[0]:040x}", f"0x{words[1]:040x}"
        amount, fee = words[2], words[3]
        assert words[4] == 0  # sqrtPriceLimitX96 selalu 0
        mid = self.tiers.get(fee)
        if mid is None:
            return None
        # Fee pool: pembeli token membayar mid x (1 + fee), penjual menerima mid x (1 - fee).
        rate = D(fee).scaleb(-6) if self.charge_fee else D(0)
        price = mid * (1 + rate) if token_in == USDC.lower() else mid * (1 - rate)
        if head == IN_SELECTOR:
            return self._exact_in(token_in, token_out, amount, price)
        assert head == OUT_SELECTOR, head
        return self._exact_out(token_in, token_out, amount, price)

    def _exact_in(self, token_in: str, token_out: str, amount: int, price: Decimal) -> int:
        value = D(amount).scaleb(-DECIMALS[token_in])
        selling = token_in != USDC.lower()
        notional = value * price if selling else value
        received = notional * (1 - notional * self.impact_per_quote)
        out = received if selling else received / price
        return int(out.scaleb(DECIMALS[token_out]).to_integral_value(rounding=ROUND_FLOOR))

    def _exact_out(self, token_in: str, token_out: str, amount: int, price: Decimal) -> int:
        value = D(amount).scaleb(-DECIMALS[token_out])
        buying = token_out != USDC.lower()
        notional = value * price if buying else value
        cost = notional * (1 + notional * self.impact_per_quote)
        spent = cost if buying else cost / price
        return int(spent.scaleb(DECIMALS[token_in]).to_integral_value(rounding=ROUND_CEILING))

    def calls(self) -> int:
        return len(self.requests)
