"""Data pasar DEX EVM dari kontrak Uniswap v3 QuoterV2 lewat `eth_call` RPC publik (F7-4, B47).

Tanpa wallet dan tanpa kunci: hanya `eth_call` (simulasi, tidak ada transaksi). Quote satu swap:
- `quoteExactInputSingle((tokenIn, tokenOut, amountIn, fee, sqrtPriceLimitX96=0))` ->
  `(amountOut, sqrtPriceX96After, initializedTicksCrossed, gasEstimate)`;
  `quoteExactOutputSingle((tokenIn, tokenOut, amount, fee, 0))` -> `(amountIn, ...)`.
  Dengan batas harga 0, QuoterV2 me-revert ExactOut yang tidak bisa dipenuhi penuh.
- Semua tier fee di config (default 100/500/3000/10000) ditanyakan dalam SATU batch JSON-RPC
  bersama `eth_gasPrice` dan `eth_chainId`; tier tanpa pool -> revert -> dilewati. Tier terbaik:
  output terbesar (ExactIn) / input terkecil (ExactOut); seri -> tier fee terendah.
- Chain id dicek setiap batch: RPC yang salah chain (alamat sama di chain lain) = tolak.

Price impact: QuoterV2 tidak punya field impact. Impact dihitung dari quote ukuran order vs
quote acuan kecil (1/100 ukuran, minimal 1 unit) di tier yang sama dan dalam batch yang sama:
`impact% = max(0, 1 - rate_order / rate_acuan) x 100`, `rate = output / input`. Fee pool ada di
kedua quote sehingga saling menghapus; impact quote acuan sendiri (~1% dari impact order) tidak
dihitung, jadi angka ini sedikit di bawah impact sebenarnya. Venue tetap juga membandingkan harga
fill dengan mid quote acuan (`quote_notional`).

Fee gas: `(gasEstimate + 21000 gas dasar transaksi) x eth_gasPrice` wei -> ETH (eksak) di
`SwapQuote.network_fee`; venue mengonversinya ke token quote memakai harga WETH. Fee data L1
Base (OP Stack) tidak termasuk (butuh transaksi bertanda tangan untuk dihitung) — biasanya kecil.

ETH native diperlakukan sebagai WETH (0x4200...0006 di Base) untuk quote: pool Uniswap v3 hanya
memegang ERC-20, dan router membungkus/membuka ETH 1:1, jadi harga ETH = harga WETH.

Budget laju (review #132 H1, `evm_rpc.BASE_RPC_BUDGET`): satu quote = satu permintaan HTTP (batch).
`quote()` feed memakai jalur feed (boleh menunggu), `swap_quote()` fill + level book tambahan
memakai jalur order (tidak pernah menunggu / retry) — mekanisme bersama di `dex_quotes`.

Semua angka on-chain bilangan bulat -> `Decimal` eksak (tanpa float). Candle dari acuan Binance;
harga ETH untuk fee gas pair non-WETH juga dari acuan (`reference` token WETH, mis. ETH/USDT).
"""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

import httpx

from taos.domain.evm import (
    BASE,
    ETH_DECIMALS,
    TX_BASE_GAS,
    UNISWAP_V3_FEE_TIERS,
    check_uint,
    decode_words,
    encode_address,
    encode_uint,
    selector,
)
from taos.domain.onchain import Token, from_units
from taos.llm.retry import RetryPolicy
from taos.marketdata.dex_budget import RateLane
from taos.marketdata.dex_quotes import (
    LadderSettings,
    QuoteLadderSource,
    ReferenceSource,
    SourceTiming,
    SwapQuote,
    utcnow,
)
from taos.marketdata.evm_rpc import (
    BASE_RPC_BUDGET,
    EvmRpcClient,
    Reverted,
    RpcCall,
    RpcResult,
    hex_quantity,
)
from taos.marketdata.source import MarketDataError

VENUE = "uniswap_v3"
_PARAMS = "(address,address,uint256,uint24,uint160)"
QUOTE_EXACT_INPUT_SINGLE = selector(f"quoteExactInputSingle({_PARAMS})")  # c6a5026a
QUOTE_EXACT_OUTPUT_SINGLE = selector(f"quoteExactOutputSingle({_PARAMS})")  # bd21704a
IMPACT_PROBE_DIVISOR = 100
_RESULT_WORDS = 4
_HEADER_CALLS = 2  # eth_chainId, eth_gasPrice
_HUNDRED = Decimal(100)


@dataclass(frozen=True)
class UniswapV3Settings(LadderSettings):
    fee_tiers: tuple[int, ...] = UNISWAP_V3_FEE_TIERS
    chain_id: int = BASE.chain_id
    quoter: str = BASE.quoter_v2
    weth: str = BASE.weth


@dataclass(frozen=True)
class QuoterResult:
    """Hasil QuoterV2: `amount` = amountOut (ExactIn) atau amountIn (ExactOut)."""

    amount: int
    sqrt_price_x96_after: int
    ticks_crossed: int
    gas_estimate: int


def encode_quote_call(
    token_in: str, token_out: str, amount: int, fee: int, *, exact_out: bool
) -> str:
    """Calldata `quoteExact{Input,Output}Single` (tuple statis = 5 word berurutan)."""
    head = QUOTE_EXACT_OUTPUT_SINGLE if exact_out else QUOTE_EXACT_INPUT_SINGLE
    body = (encode_address(token_in) + encode_address(token_out) + encode_uint(amount)
            + encode_uint(fee, 24) + encode_uint(0, 160))  # fmt: skip
    return "0x" + (head + body).hex()


def decode_quote_result(data: str) -> QuoterResult:
    amount, sqrt_price, ticks, gas = decode_words(data, _RESULT_WORDS)
    return QuoterResult(amount, check_uint(sqrt_price, 160, "sqrtPriceX96After"),
                        check_uint(ticks, 32, "initializedTicksCrossed"), gas)  # fmt: skip


@dataclass(frozen=True)
class _Request:
    source: Token
    target: Token
    units: int  # input (ExactIn) atau output (ExactOut), unit terkecil
    probe: int
    exact_out: bool

    def amounts(self, quoted: int, *, probe: bool = False) -> tuple[int, int]:
        """(input, output) dalam unit untuk hasil quote `quoted`."""
        asked = self.probe if probe else self.units
        return (quoted, asked) if self.exact_out else (asked, quoted)


class UniswapV3QuoteSource(QuoteLadderSource):
    venue = VENUE
    label = "Uniswap v3"
    native_name = "WETH"

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        tokens: Mapping[str, Token],
        reference: ReferenceSource,
        *,
        settings: UniswapV3Settings | None = None,
        rpc_url: str = BASE.rpc_url,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.settings: UniswapV3Settings
        chosen = settings or UniswapV3Settings()
        super().__init__(tokens, reference, chosen, budget=BASE_RPC_BUDGET, native_id=chosen.weth,
                         timing=SourceTiming(clock, sleep, monotonic))  # fmt: skip
        self.rpc = EvmRpcClient(rpc_url, client=client, clock=clock, sleep=sleep, retry=retry)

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
        """Quote segar (tanpa cache), tier terbaik. `amount` = input (ExactIn) atau output."""
        source, target = self.tokens[input_symbol], self.tokens[output_symbol]
        units = (target if exact_out else source).to_units(amount)
        if units <= 0:
            raise MarketDataError("swap amount is below one on-chain unit", transient=False)
        request = _Request(source, target, units, max(1, units // IMPACT_PROBE_DIVISOR),
                           exact_out)  # fmt: skip
        results, received = self.rpc.batch(self._calls(request), lane=lane, blocking=blocking)
        try:
            return self._best(request, results, received)
        except ValueError as exc:
            raise MarketDataError(f"malformed QuoterV2 result: {exc}", transient=False) from None

    def _calls(self, request: _Request) -> list[RpcCall]:
        calls = [RpcCall("eth_chainId"), RpcCall("eth_gasPrice")]
        for fee in self.settings.fee_tiers:
            for units in (request.units, request.probe):
                data = encode_quote_call(request.source.address, request.target.address, units,
                                         fee, exact_out=request.exact_out)  # fmt: skip
                calls.append(RpcCall("eth_call", ({"to": self.settings.quoter, "data": data},
                                                  "latest")))  # fmt: skip
        return calls

    def _best(self, request: _Request, results: list[RpcResult], received: datetime) -> SwapQuote:
        chain_id = hex_quantity(results[0], "eth_chainId")
        if chain_id != self.settings.chain_id:
            raise MarketDataError(f"RPC is on chain {chain_id}, expected"
                                  f" {self.settings.chain_id}", transient=False)  # fmt: skip
        gas_price = hex_quantity(results[1], "eth_gasPrice")
        quotes = self._tier_quotes(results)
        if not quotes:
            raise MarketDataError(
                f"no Uniswap v3 pool for {request.source.symbol}->{request.target.symbol}"
                f" at fee tiers {list(self.settings.fee_tiers)}", transient=False,
            )  # fmt: skip
        pick = min if request.exact_out else max
        fee, main, probe = pick(quotes, key=lambda q: q[1].amount)  # seri -> tier pertama
        if isinstance(probe, Reverted):
            raise MarketDataError("reference quote for price impact reverted", transient=False)
        in_units, out_units = request.amounts(main.amount)
        reference = request.amounts(decode_quote_result(probe).amount, probe=True)
        impact = _impact((in_units, out_units), reference)
        gas_eth = from_units((main.gas_estimate + TX_BASE_GAS) * gas_price, ETH_DECIMALS)
        return SwapQuote(request.source, request.target, request.source.from_units(in_units),
                         request.target.from_units(out_units), impact, received,
                         network_fee=gas_eth, fee_tier=fee)  # fmt: skip

    def _tier_quotes(self, results: list[RpcResult]) -> list[tuple[int, QuoterResult, RpcResult]]:
        quotes: list[tuple[int, QuoterResult, RpcResult]] = []
        for index, fee in enumerate(self.settings.fee_tiers):
            main = results[_HEADER_CALLS + 2 * index]
            probe = results[_HEADER_CALLS + 2 * index + 1]
            if isinstance(main, Reverted):
                continue  # tidak ada pool / likuiditas di tier ini
            quotes.append((fee, decode_quote_result(main), probe))
        return quotes


def _impact(order: tuple[int, int], probe: tuple[int, int]) -> Decimal:
    """Persen: seberapa buruk rate (output/input) order dibanding rate quote acuan kecil."""
    (order_in, order_out), (probe_in, probe_out) = order, probe
    if order_in <= 0 or probe_in <= 0 or probe_out <= 0:
        raise ValueError("quoted amounts must be positive")
    ratio = Decimal(order_out * probe_in) / Decimal(order_in * probe_out)
    return max(Decimal(0), (1 - ratio) * _HUNDRED)
