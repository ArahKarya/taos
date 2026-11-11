"""F7-3 (#130): quote ExactIn live dan `POST /swap/v1/swap` Jupiter sesuai yang dipin signer."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from taos.domain.onchain import Token
from taos.domain.types import PriceQuote
from taos.marketdata.jupiter import JupiterQuoteSource, RateBudgetError
from taos.marketdata.source import MarketDataError
from taos.venues.base import VenueBackoffError, VenueError
from taos.venues.solana_jupiter import PINNED_DEXES, JupiterSwapBuilder
from tests.unit.marketdata.jupiter_fake import LIVE_SOL_TO_USDC, SOL_MINT, USDC_MINT, FakeJupiter

D = Decimal
NOW = datetime(2026, 11, 11, tzinfo=UTC)
TOKENS = {"SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"), "USDC": Token("USDC", USDC_MINT, 6)}
RAW_QUOTE = '{"inAmount":"1000000000","timeTaken":0.000994641,"priceImpactPct":"0.0001"}'
SWAP_OK = {"swapTransaction": "AQID", "lastValidBlockHeight": 456789012,
           "prioritizationFeeLamports": 1234}  # fmt: skip


class _Reference:
    def candles(self, *args: object, **kwargs: object) -> list[object]:
        return []

    def quote(self, symbol: str) -> PriceQuote:
        raise AssertionError("not used")


def _source(fake: FakeJupiter, monotonic: float = 0.0) -> JupiterQuoteSource:
    return JupiterQuoteSource(TOKENS, _Reference(), client=fake.client(),  # type: ignore[arg-type]
                              clock=lambda: NOW, sleep=lambda _s: None,
                              monotonic=lambda: monotonic)  # fmt: skip


def test_live_quote_is_exact_in_with_pinned_dexes_and_raw_text() -> None:
    fake = FakeJupiter()

    live = _source(fake).live_swap_quote("SOL", "USDC", D("1"), dexes=PINNED_DEXES)

    params = fake.requests[0].url.params
    assert params["dexes"] == "Whirlpool,Raydium CLMM,Meteora DLMM"
    assert params["swapMode"] == "ExactIn"
    assert live.in_units == 1_000_000_000
    assert live.min_out_units == int(LIVE_SOL_TO_USDC["otherAmountThreshold"])  # type: ignore[arg-type]
    assert json.loads(live.raw)["inAmount"] == "1000000000"
    assert live.quote.in_amount == D(1)


def test_live_quote_refuses_a_platform_fee() -> None:
    fake = FakeJupiter()
    original = fake.handle

    def with_fee(request: httpx.Request) -> httpx.Response:
        body = json.loads(original(request).content)
        return httpx.Response(200, json={**body, "platformFee": {"amount": "1", "feeBps": 20}})

    fake.handle = with_fee  # type: ignore[method-assign]

    with pytest.raises(MarketDataError, match="platform fee"):
        _source(fake).live_swap_quote("SOL", "USDC", D("1"), dexes=PINNED_DEXES)


def test_live_quote_uses_the_order_lane_without_waiting() -> None:
    fake = FakeJupiter()
    source = _source(fake)
    source.order_slot()
    source.order_slot()

    with pytest.raises(RateBudgetError):
        source.live_swap_quote("SOL", "USDC", D("1"), dexes=PINNED_DEXES)
    assert fake.requests == []


def test_swap_request_is_pinned_and_passes_the_quote_through_verbatim() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SWAP_OK)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    builder = JupiterSwapBuilder(
        "https://lite-api.jup.ag/", max_priority_fee_lamports=50_000, client=client
    )

    built = builder.build(RAW_QUOTE, "Wallet111")

    assert (built.transaction, built.last_valid_block_height) == ("AQID", 456789012)
    request = seen[0]
    assert request.url.path == "/swap/v1/swap"
    text = request.content.decode()
    assert text.startswith('{"quoteResponse":' + RAW_QUOTE + ",")  # angka tidak lewat float
    body = json.loads(text)
    assert body["userPublicKey"] == "Wallet111"
    assert body["wrapAndUnwrapSol"] is True
    assert body["dynamicComputeUnitLimit"] is True
    assert body["prioritizationFeeLamports"]["priorityLevelWithMaxLamports"]["maxLamports"] == (
        50_000
    )
    assert "feeAccount" not in body


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(429), VenueBackoffError),
        (httpx.Response(503), VenueBackoffError),
        (httpx.Response(400, json={"error": "bad"}), VenueError),
        (httpx.Response(200, json={"lastValidBlockHeight": 1}), VenueError),
        (httpx.Response(200, json={**SWAP_OK, "lastValidBlockHeight": "1"}), VenueError),
        (httpx.Response(200, json={**SWAP_OK, "simulationError": {"error": "x"}}), VenueError),
    ],
)
def test_swap_failures_never_produce_a_transaction(
    response: httpx.Response, error: type[Exception]
) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _r: response))
    builder = JupiterSwapBuilder("https://x.test", max_priority_fee_lamports=0, client=client)

    with pytest.raises(error):
        builder.build(RAW_QUOTE, "Wallet111")


def test_network_error_is_a_backoff() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = httpx.Client(transport=httpx.MockTransport(down))
    builder = JupiterSwapBuilder("https://x.test", max_priority_fee_lamports=0, client=client)

    with pytest.raises(VenueBackoffError):
        builder.build(RAW_QUOTE, "Wallet111")
    assert json.loads(builder.request_body(RAW_QUOTE, "W"))["prioritizationFeeLamports"] == 0
