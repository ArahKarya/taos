"""F7-4: sumber data Uniswap v3 QuoterV2 di Base (eth_call batch, tier terbaik, impact, gas)."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from taos.domain.onchain import Token
from taos.domain.types import Candle
from taos.llm.retry import RetryPolicy
from taos.marketdata.evm_rpc import EvmRpcClient, RpcCall
from taos.marketdata.source import MarketDataError
from taos.marketdata.uniswap_v3 import (
    UniswapV3QuoteSource,
    UniswapV3Settings,
    decode_quote_result,
    encode_quote_call,
)
from tests.unit.marketdata.uniswap_fake import (
    CBBTC,
    LIVE_EXACT_IN_CALLDATA,
    LIVE_EXACT_IN_RESULT,
    LIVE_SQRT_PRICE,
    USDC,
    WETH,
    FakeBaseRpc,
)

D = Decimal
NOW = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
TOKENS = {
    "WETH": Token("WETH", WETH, 18, "ETH/USDT", chain="base"),
    "USDC": Token("USDC", USDC, 6, chain="base"),
    "CBBTC": Token("CBBTC", CBBTC, 8, "BTC/USDT", chain="base"),
}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Reference:
    venue = "binance"

    def __init__(self) -> None:
        self.asked: list[str] = []

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        self.asked.append(symbol)
        return [Candle("binance", symbol, timeframe, NOW, D(1), D(2), D(1), D(2), D(3))]


def _source(
    fake: FakeBaseRpc, clock: Clock | None = None, **settings: object
) -> tuple[UniswapV3QuoteSource, list[float]]:
    sleeps: list[float] = []
    source = UniswapV3QuoteSource(
        TOKENS, Reference(), settings=UniswapV3Settings(**settings),  # type: ignore[arg-type]
        client=fake.client(), clock=clock or Clock(), sleep=sleeps.append,
        monotonic=lambda: 0.0, retry=RetryPolicy(max_attempts=3, base_delay=1, max_delay=10),
    )  # fmt: skip
    return source, sleeps


# --- ABI ---------------------------------------------------------------------------------------


def test_encode_matches_live_calldata() -> None:
    data = encode_quote_call(WETH, USDC, 10**18, 500, exact_out=False)

    assert data == LIVE_EXACT_IN_CALLDATA


def test_exact_output_uses_its_own_selector() -> None:
    data = encode_quote_call(USDC, WETH, 10**18, 500, exact_out=True)

    assert data.startswith("0xbd21704a")
    assert data[10:] == LIVE_EXACT_IN_CALLDATA[10:].replace(
        WETH[2:].lower(), "X").replace(USDC[2:].lower(), WETH[2:].lower()).replace(
        "X", USDC[2:].lower())  # fmt: skip


def test_decode_live_result_exactly() -> None:
    result = decode_quote_result(LIVE_EXACT_IN_RESULT)

    assert result.amount == 2_064_636_304  # 2064.636304 USDC untuk 1 WETH
    assert TOKENS["USDC"].from_units(result.amount) == D("2064.636304")
    assert result.sqrt_price_x96_after == LIVE_SQRT_PRICE
    assert result.ticks_crossed == 1
    assert result.gas_estimate == 81_619


def test_decode_rejects_garbage_high_bits() -> None:
    words = LIVE_EXACT_IN_RESULT[2:]
    bad_ticks = "0x" + words[:128] + "ff" + words[130:]

    with pytest.raises(ValueError, match="uint32"):
        decode_quote_result(bad_ticks)


# --- swap quote ------------------------------------------------------------------------------


def test_exact_in_picks_tier_with_most_output() -> None:
    fake = FakeBaseRpc(tiers={100: D(1990), 500: D(2000), 3000: D(1995)}, impact_per_quote=D(0))
    source, _ = _source(fake)

    quote = source.swap_quote("WETH", "USDC", D(1))

    # jual: 1990 x 0.9999 = 1989.801; 2000 x 0.9995 = 1999; 1995 x 0.997 = 1989.015
    assert quote.fee_tier == 500
    assert quote.out_amount == D(1999)
    assert quote.in_amount == D(1)
    assert fake.calls() == 1  # semua tier + gas + chain id dalam satu batch HTTP


def test_exact_out_picks_tier_with_least_input() -> None:
    fake = FakeBaseRpc(tiers={500: D(2000), 3000: D(1995)}, impact_per_quote=D(0))
    source, _ = _source(fake)

    quote = source.swap_quote("USDC", "WETH", D("0.5"), exact_out=True)

    # beli 0.5: 2000 x 1.0005 / 2 = 1000.5; 1995 x 1.003 / 2 = 1000.4925
    assert quote.fee_tier == 3000
    assert quote.in_amount == D("1000.4925")
    assert quote.out_amount == D("0.5")


def test_tie_goes_to_the_lowest_fee_tier() -> None:
    fake = FakeBaseRpc(tiers={500: D(2000), 3000: D(2000)}, impact_per_quote=D(0),
                       charge_fee=False)  # fmt: skip

    assert _source(fake)[0].swap_quote("WETH", "USDC", D(1)).fee_tier == 500


def test_reverted_tiers_are_skipped_and_all_reverted_fails_closed() -> None:
    fake = FakeBaseRpc(tiers={10000: D(1980)}, impact_per_quote=D(0))
    source, _ = _source(fake)

    assert source.swap_quote("WETH", "USDC", D(1)).fee_tier == 10000
    fake.tiers = {}
    with pytest.raises(MarketDataError, match="no Uniswap v3 pool") as caught:
        source.swap_quote("WETH", "USDC", D(1))
    assert not caught.value.transient


def test_only_configured_fee_tiers_are_asked() -> None:
    fake = FakeBaseRpc(tiers={500: D(2000), 3000: D(2100)}, impact_per_quote=D(0))
    source, _ = _source(fake, fee_tiers=(500,))

    assert source.swap_quote("WETH", "USDC", D(1)).fee_tier == 500
    (batch,) = fake.requests
    assert len(batch) == 2 + 2  # chain id, gas price, quote order + quote acuan


def test_gas_fee_is_estimate_plus_base_gas_times_gas_price_in_eth() -> None:
    fake = FakeBaseRpc(gas_price=6_000_000, gas_estimate=81_619)
    source, _ = _source(fake)

    quote = source.swap_quote("WETH", "USDC", D(1))

    # (81_619 + 21_000) x 6_000_000 wei = 615_714_000_000 wei = 0.000000615714 ETH, eksak.
    assert quote.network_fee == D("0.000000615714")


def test_price_impact_from_order_vs_small_reference_quote() -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D("0.00001"), charge_fee=False)
    source, _ = _source(fake)

    quote = source.swap_quote("WETH", "USDC", D(1))

    # order 2000 USDC -> impact 2%; acuan 0.01 WETH = 20 USDC -> 0.02%.
    # 1 - (1 - 0.02) / (1 - 0.0002) = 1.980...%
    assert quote.out_amount == D(1960)
    assert D("1.98") < quote.price_impact_pct < D("1.99")
    _calls = fake.requests[0]
    probe = [c for c in _calls if c["method"] == "eth_call"][1]
    assert "000000000000000000000000000000000000000000000000002386f26fc10000" in json.dumps(probe)


def test_no_impact_when_rates_match() -> None:
    fake = FakeBaseRpc(impact_per_quote=D(0))

    assert _source(fake)[0].swap_quote("WETH", "USDC", D(1)).price_impact_pct == 0


def test_wrong_chain_is_refused() -> None:
    source, _ = _source(FakeBaseRpc(chain_id=1))

    with pytest.raises(MarketDataError, match="chain 1") as caught:
        source.swap_quote("WETH", "USDC", D(1))
    assert not caught.value.transient


def test_amount_below_one_unit_is_refused_without_rpc() -> None:
    fake = FakeBaseRpc()

    with pytest.raises(MarketDataError, match="one on-chain unit"):
        _source(fake)[0].swap_quote("USDC", "WETH", D("0.0000001"))
    assert fake.calls() == 0


# --- MarketDataSource -----------------------------------------------------------------------


def test_quote_book_rules_and_reference_candles() -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(0), charge_fee=False)
    source, _ = _source(fake)

    quote = source.quote("WETH/USDC")
    book = source.order_book("WETH/USDC")
    rules = source.market_rules("WETH/USDC")
    candles = source.candles("WETH/USDC", "1h")

    assert (quote.venue, quote.bid, quote.ask) == ("uniswap_v3", D(2000), D(2000))
    assert len(book.asks) == 2
    assert (rules.lot_size, rules.tick_size) == (D("1E-18"), D("0.000001"))
    assert candles[0].venue == "uniswap_v3"
    assert candles[0].symbol == "WETH/USDC"
    assert source.reference.asked == ["ETH/USDT"]  # type: ignore[attr-defined]
    assert source.native_token == TOKENS["WETH"]


def test_quotes_are_cached_for_ttl() -> None:
    clock = Clock()
    fake = FakeBaseRpc()
    source, _ = _source(fake, clock)

    source.quote("WETH/USDC")
    calls = fake.calls()
    source.quote("WETH/USDC")
    assert fake.calls() == calls
    clock.now += timedelta(seconds=6)
    source.quote("WETH/USDC")
    assert fake.calls() == calls * 2


def test_rate_limit_is_retried_with_backoff() -> None:
    fake = FakeBaseRpc(statuses=[429, 503])
    source, sleeps = _source(fake)

    assert source.swap_quote("WETH", "USDC", D(1)).out_amount > 0
    assert sleeps == [1, 2]


def test_persistent_rate_limit_fails_closed_as_transient() -> None:
    source, _ = _source(FakeBaseRpc(statuses=[429, 429, 429]))

    with pytest.raises(MarketDataError, match="429") as caught:
        source.swap_quote("WETH", "USDC", D(1))
    assert caught.value.transient


def test_json_rpc_errors_inside_batch_are_transient() -> None:
    fake = FakeBaseRpc(rpc_errors=[-32005])
    source, sleeps = _source(fake)

    assert source.swap_quote("WETH", "USDC", D(1)).out_amount > 0
    assert sleeps == [1]


def test_client_rate_limiter_waits_before_the_eleventh_request() -> None:
    sleeps: list[float] = []
    client = EvmRpcClient("https://rpc.test", client=FakeBaseRpc().client(),
                          sleep=sleeps.append, monotonic=lambda: 0.0)  # fmt: skip
    for _ in range(11):
        client.batch([RpcCall("eth_chainId")])

    assert sleeps == [10.0]


def test_rpc_client_refuses_state_changing_methods() -> None:
    fake = FakeBaseRpc()
    client = EvmRpcClient("https://rpc.test", client=fake.client())

    with pytest.raises(MarketDataError, match="eth_sendRawTransaction"):
        client.batch([RpcCall("eth_sendRawTransaction", ("0x00",))])
    assert fake.calls() == 0


@pytest.mark.parametrize(
    "body",
    [
        {"jsonrpc": "2.0", "id": 0, "result": "0x1"},  # bukan array
        [{"jsonrpc": "2.0", "id": 5, "result": "0x1"}],  # id tidak cocok
        [{"jsonrpc": "2.0", "id": 0, "result": 1}],  # bukan hex
    ],
)
def test_malformed_batch_responses_fail_closed(body: object) -> None:
    client = EvmRpcClient("https://rpc.test", client=httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=body))))  # fmt: skip

    with pytest.raises(MarketDataError, match="malformed") as caught:
        client.batch([RpcCall("eth_chainId")])
    assert not caught.value.transient


def test_network_error_is_transient() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    client = EvmRpcClient("https://rpc.test", client=httpx.Client(
        transport=httpx.MockTransport(boom)), sleep=lambda _s: None)  # fmt: skip

    with pytest.raises(MarketDataError, match="network") as caught:
        client.batch([RpcCall("eth_chainId")])
    assert caught.value.transient
