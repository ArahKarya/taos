"""F7-1: runtime paper memilih Jupiter + PaperDexVenue untuk venue `chain: solana`; posisi DEX
dijaga stop guardian (tanpa stop native) dan ditutup saat harga turun ke stop."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import TaosConfig
from taos.domain.onchain import Token
from taos.domain.types import Candle, OrderIntent, PriceQuote
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings
from taos.runtime import build_paper_runtime, dex_tokens, public_source
from taos.venues.paper_dex import PaperDexVenue
from tests.unit.marketdata.jupiter_fake import SOL_MINT, USDC_MINT, FakeJupiter

D = Decimal
SYMBOL = "SOL/USDC"
CONFIG = f"""
equity_allocation: 1000
base_currency: USDC
venues:
  jup:
    type: paper
    chain: solana
    slippage_bps: 80
    quote_notional: 400
    priority_fee_lamports: 10000
    tokens:
      SOL: {{mint: {SOL_MINT}, decimals: 9, reference: SOL/USDT}}
      USDC: {{mint: {USDC_MINT}, decimals: 6}}
risk:
  max_price_age_s: 15
  stop_attach_timeout_s: 15
  allowlist:
    jup: [{SYMBOL}]
"""


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now


class Reference:
    """Candle acuan Binance palsu: range 2 USDC per jam (ATR 1h ~ 2)."""

    venue = "binance"

    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        start = self.clock().replace(minute=0, second=0) - timedelta(hours=limit)
        return [Candle("binance", symbol, timeframe, start + timedelta(hours=i), D(100), D(101),
                       D(99), D(100), D(5)) for i in range(limit)]  # fmt: skip

    def quote(self, symbol: str) -> PriceQuote:
        raise AssertionError("SOL/USDC values its fee at the fill price")


def _profile() -> ProfilePaths:
    paths = init_profile("jup").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    return paths


def test_public_source_for_dex_profile_is_jupiter_with_reference_candles() -> None:
    config: TaosConfig = load_config(_profile().config)
    source = public_source(config)

    assert isinstance(source, JupiterQuoteSource)
    assert isinstance(source.reference, BinancePublicSource)
    assert source.settings == JupiterSettings(
        quote_notional=D(400), book_multiples=(1,), quote_ttl=timedelta(seconds=10),
        slippage_bps=80, min_notional=D(1), max_quote_age=timedelta(seconds=15),
    )  # fmt: skip
    assert dex_tokens(config.venues["jup"])["SOL"].decimals == 9


def test_guardian_closes_dex_position_when_price_drops() -> None:
    _profile()
    clock = Clock()
    fake = FakeJupiter(price=D(100), impact_per_quote=D(0))
    tokens = {"SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"), "USDC": Token("USDC", USDC_MINT, 6)}
    source = JupiterQuoteSource(tokens, Reference(clock), client=fake.client(), clock=clock,
                                sleep=lambda _s: None)  # fmt: skip
    runtime = build_paper_runtime("jup", source=source, clock=clock, with_cache=False)
    try:
        assert isinstance(runtime.venue, PaperDexVenue)
        assert not runtime.venue.capabilities().native_stop
        intent = OrderIntent(
            venue="jup",
            symbol=SYMBOL,
            side="buy",
            type="market",
            qty=D("0.09"),
            attached_stop_loss=D(97),
            created_at=clock(),
        )
        result = runtime.oms.submit(intent)
        assert result.accepted, result.reason
        position = runtime.oms.journal.position("jup", SYMBOL)
        assert position is not None
        assert position.stop_mode == "guardian"
        assert runtime.venue.balances()["SOL"].free == D("0.09")

        fake.price = D(96)
        clock.now += timedelta(seconds=11)  # cache quote (TTL 10 s) kedaluwarsa
        runtime.guardian_feed.poll_once()
        runtime.guardian.tick()

        closed = runtime.oms.journal.position("jup", SYMBOL)
        assert closed is None or closed.qty == 0
        assert runtime.venue.balances()["SOL"].free == 0
        sells = [r for r in fake.requests if r.url.params["inputMint"] == SOL_MINT]
        assert sells[-1].url.params["amount"] == "90000000"  # 0.09 SOL, unit on-chain
    finally:
        runtime.close()
