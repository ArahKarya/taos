"""F7-4: runtime paper memilih Uniswap v3 (QuoterV2 via eth_call) + QuoteDexVenue untuk venue
`chain: base`; posisi dijaga stop guardian (tanpa stop native) dan ditutup lewat OMS."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.domain.evm import BASE
from taos.domain.onchain import Token
from taos.domain.types import Candle, OrderIntent, PriceQuote
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.uniswap_v3 import UniswapV3QuoteSource
from taos.runtime import RuntimeConfigError, build_paper_runtime, public_source
from taos.runtime_dex import dex_tokens, uniswap_settings
from taos.venues.paper_dex import PaperDexVenue, QuoteDexVenue
from tests.unit.marketdata.uniswap_fake import USDC, WETH, FakeBaseRpc

D = Decimal
SYMBOL = "WETH/USDC"
CONFIG = f"""
equity_allocation: 10000
base_currency: USDC
venues:
  uni:
    type: paper
    chain: base
    slippage_bps: 80
    quote_notional: 50
    fee_tiers: [500, 3000]
    tokens:
      WETH: {{address: "{WETH}", decimals: 18, reference: ETH/USDT}}
      USDC: {{address: "{USDC}", decimals: 6}}
risk:
  allowlist:
    uni: [{SYMBOL}]
"""


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now


class Reference:
    """Candle acuan Binance palsu: range 40 USDC per jam (ATR 1h ~ 40)."""

    venue = "binance"

    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def quote(self, symbol: str) -> PriceQuote:
        now = self.clock()
        return PriceQuote("binance", symbol, D(2000), D(2001), D("2000.5"), now, now)

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        start = self.clock().replace(minute=0, second=0) - timedelta(hours=limit)
        return [Candle("binance", symbol, timeframe, start + timedelta(hours=i), D(2000), D(2020),
                       D(1980), D(2000), D(5)) for i in range(limit)]  # fmt: skip


def _profile(text: str = CONFIG) -> ProfilePaths:
    paths = init_profile("uni").paths
    paths.config.write_text(text, encoding="utf-8")
    return paths


def test_public_source_for_base_profile_is_uniswap_with_reference_candles() -> None:
    config = load_config(_profile().config)
    source = public_source(config)

    assert isinstance(source, UniswapV3QuoteSource)
    assert isinstance(source.reference, BinancePublicSource)
    assert source.rpc.url == "https://mainnet.base.org"
    assert source.settings == uniswap_settings(config.venues["uni"], max_quote_age_s=10)
    assert source.settings.fee_tiers == (500, 3000)
    assert source.settings.quoter == BASE.quoter_v2
    assert source.settings.chain_id == 8453
    assert source.settings.quote_notional == D(50)
    assert dex_tokens(config.venues["uni"])["WETH"].chain == "base"


def test_rpc_url_override_is_used() -> None:
    text = CONFIG.replace(
        "    chain: base\n", "    chain: base\n    rpc_url: https://rpc.example.org\n"
    )
    source = public_source(load_config(_profile(text).config))

    assert isinstance(source, UniswapV3QuoteSource)
    assert source.rpc.url == "https://rpc.example.org"


def test_base_venue_refuses_non_uniswap_source() -> None:
    _profile()
    clock = Clock()

    with pytest.raises(RuntimeConfigError, match="Uniswap v3"):
        build_paper_runtime("uni", source=Reference(clock), clock=clock,  # type: ignore[arg-type]
                            with_cache=False)  # fmt: skip


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        (FakeBaseRpc(decimals={USDC.lower(): 18}), "USDC: decimals\\(\\) on chain is 18"),
        (FakeBaseRpc(no_code={WETH.lower()}), "WETH: no contract"),
    ],
)
def test_runtime_refuses_a_venue_whose_tokens_do_not_check_out(
    fake: FakeBaseRpc, message: str
) -> None:
    _profile()
    clock = Clock()
    tokens = {"WETH": Token("WETH", WETH, 18, "ETH/USDT", chain="base"),
              "USDC": Token("USDC", USDC, 6, chain="base")}  # fmt: skip
    source = UniswapV3QuoteSource(tokens, Reference(clock), client=fake.client(), clock=clock,
                                  sleep=lambda _s: None)  # fmt: skip

    with pytest.raises(RuntimeConfigError, match=f"on-chain token check failed: {message}"):
        build_paper_runtime("uni", source=source, clock=clock, with_cache=False)


def test_guardian_closes_evm_position_when_price_drops() -> None:
    _profile()
    clock = Clock()
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(0), charge_fee=False)
    tokens = {"WETH": Token("WETH", WETH, 18, "ETH/USDT", chain="base"),
              "USDC": Token("USDC", USDC, 6, chain="base")}  # fmt: skip
    source = UniswapV3QuoteSource(tokens, Reference(clock), client=fake.client(), clock=clock,
                                  sleep=lambda _s: None)  # fmt: skip
    runtime = build_paper_runtime("uni", source=source, clock=clock, with_cache=False)
    try:
        assert isinstance(runtime.venue, QuoteDexVenue)
        assert not isinstance(runtime.venue, PaperDexVenue)  # fee gas dari quote, bukan lamport
        assert not runtime.venue.capabilities().native_stop
        intent = OrderIntent(venue="uni", symbol=SYMBOL, side="buy", type="market",
                             qty=D("0.01"), attached_stop_loss=D(1900),
                             created_at=clock())  # fmt: skip
        result = runtime.oms.submit(intent)
        assert result.accepted, result.reason
        position = runtime.oms.journal.position("uni", SYMBOL)
        assert position is not None
        assert position.stop_mode == "guardian"
        assert runtime.venue.balances()["WETH"].free == D("0.01")

        fake.tiers = {500: D(1890)}
        clock.now += timedelta(seconds=11)  # cache quote kedaluwarsa (TTL default sumber 10 s)
        runtime.guardian_feed.poll_once()
        runtime.guardian.tick()

        closed = runtime.oms.journal.position("uni", SYMBOL)
        assert closed is None or closed.qty == 0
        assert runtime.venue.balances()["WETH"].free == 0
        last = next(c for c in fake.requests[-1] if c["method"] == "eth_call")
        data = str(last["params"][0]["data"])  # type: ignore[index]
        assert data.startswith("0xc6a5026a")  # jual = quoteExactInputSingle
        assert data[10 + 128 : 10 + 192] == format(10**16, "064x")  # 0.01 WETH dalam wei
    finally:
        runtime.close()
