"""B50: Indodax/Tokocrypto di runtime paper, shadow tanpa akun, backtest, dan penolakan live."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from taos.config.loader import load_config
from taos.config.profile import init_profile
from taos.config.schema import TaosConfig
from taos.domain.types import Candle, MarketRules, OrderBook, OrderIntent, PriceQuote
from taos.live_runtime import build_live_runtime, live_venue_name
from taos.marketdata.exchanges import SPOT_EXCHANGES, public_only_exchanges, spot_exchange
from taos.marketdata.indodax_public import IndodaxPublicSource
from taos.marketdata.tokocrypto_public import TokocryptoPublicSource
from taos.runtime import RuntimeConfigError, build_paper_runtime, paper_native_stop, public_source
from taos.venues.paper import PaperVenue
from taos.venues.shadow import ShadowVenue

D = Decimal
SYMBOL = "BTC/IDR"
CONFIG = """mode: {mode}
base_currency: IDR
equity_allocation: 100000000
venues:
  {exchange}:
    type: {type}
    exchange: {exchange}
risk:
  allowlist:
    {exchange}: [BTC/IDR]
  max_price_age_s: 35
  stop_attach_timeout_s: 35
"""


class IdrSource:
    """Pasar BTC/IDR tanpa jaringan dengan aturan Indodax (tick 1000, min order 10.000 IDR)."""

    def __init__(self, venue: str = "indodax") -> None:
        self.venue = venue
        self.bid, self.ask = D(1335057000), D(1336482000)

    def _now(self) -> datetime:
        return datetime.now(UTC)

    def quote(self, symbol: str) -> PriceQuote:
        now = self._now()
        return PriceQuote(self.venue, symbol, self.bid, self.ask, (self.bid + self.ask) / 2, now,
                          now)  # fmt: skip

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        now = self._now()
        return OrderBook(self.venue, symbol, ((self.bid, D(5)),), ((self.ask, D(5)),), now, now)

    def candles(
        self, symbol: str, timeframe: str, since: object = None, limit: int = 500
    ) -> list[Candle]:
        start = self._now() - timedelta(hours=limit + 1)
        mid, high, low = D(1335000000), D(1345000000), D(1325000000)
        return [
            Candle(self.venue, symbol, timeframe, start + timedelta(hours=i), mid, high, low, mid,
                   D(1))
            for i in range(limit)
        ]  # fmt: skip

    def market_rules(self, symbol: str) -> MarketRules:
        return MarketRules(symbol, "BTC", "IDR", D(1000), D("0.00000001"), D("0.00000748"),
                           D(10000))  # fmt: skip


def _profile(mode: str, exchange: str = "indodax", venue_type: str = "paper") -> TaosConfig:
    paths = init_profile("idr").paths
    text = CONFIG.format(mode=mode, exchange=exchange, type=venue_type)
    paths.config.write_text(text, encoding="utf-8")
    return load_config(paths.config)


def _buy(venue: str = "indodax", qty: str = "0.0005") -> OrderIntent:
    # 0.0005 BTC x 1.336.482.000 = 668.241 IDR: < 1% dari 100.000.000 (tanpa stop native, R8).
    return OrderIntent(venue=venue, symbol=SYMBOL, side="buy", type="market", qty=D(qty),
                       attached_stop_loss=D(1300000000))  # fmt: skip


@pytest.mark.parametrize(
    ("exchange", "kind"),
    [("indodax", IndodaxPublicSource), ("tokocrypto", TokocryptoPublicSource)],
)
def test_public_source_picks_the_exchange_data(exchange: str, kind: type[Any]) -> None:
    config = _profile("paper", exchange)

    assert isinstance(public_source(config), kind)


def test_venue_base_url_overrides_the_default() -> None:
    config = _profile("paper")
    venue = config.venues["indodax"].model_copy(update={"base_url": "https://mirror.example"})
    config = config.model_copy(update={"venues": {"indodax": venue}})
    source = public_source(config)

    assert isinstance(source, IndodaxPublicSource)
    assert vars(vars(source)["_rest"])["_base_url"] == "https://mirror.example"


def test_binance_mirror_in_marketdata_base_url_is_not_used_for_indodax() -> None:
    config = _profile("paper")
    mirror = config.marketdata.model_copy(update={"base_url": "https://binance-mirror.example"})
    source = public_source(config.model_copy(update={"marketdata": mirror}))

    assert vars(vars(source)["_rest"])["_base_url"] == "https://indodax.com"


def test_native_stop_follows_the_catalog() -> None:
    assert paper_native_stop("indodax") is False  # trade API: limit/market saja
    assert paper_native_stop("tokocrypto") is True  # STOP_LOSS_LIMIT di orderTypes
    assert paper_native_stop("binance") is True
    assert paper_native_stop("bybit") is True
    assert paper_native_stop("unknown-exchange") is False
    assert {"indodax", "tokocrypto", "bybit", "okx"} <= public_only_exchanges()
    assert set(SPOT_EXCHANGES) >= {"binance", "bybit", "okx", "indodax", "tokocrypto"}


def test_paper_indodax_trades_in_idr_with_the_guardian() -> None:
    _profile("paper")
    runtime = build_paper_runtime("idr", source=IdrSource(), with_cache=False)
    try:
        venue = runtime.venue
        assert isinstance(venue, PaperVenue)
        assert venue.capabilities().native_stop is False
        assert venue.balances()["IDR"].free == D(100000000)
        result = runtime.oms.submit(_buy())

        assert result.decision.approved, result.reason
        position = runtime.oms.journal.position("indodax", SYMBOL)
        assert position is not None
        # Fee beli dipotong dari aset base: 0.2% Indodax (0.1% default akan memberi 0.0004995).
        assert position.qty == D("0.0005") * (1 - D("0.002"))
        assert position.stop_mode == "guardian"
    finally:
        runtime.close()


def test_paper_order_too_large_without_native_stop_is_refused() -> None:
    _profile("paper")
    runtime = build_paper_runtime("idr", source=IdrSource(), with_cache=False)
    try:
        # 0.001 BTC = 1.336.482 IDR > 1% ekuitas (venue tanpa stop native, R8).
        result = runtime.oms.submit(_buy(qty="0.001"))
        assert not result.decision.approved
    finally:
        runtime.close()


@pytest.mark.parametrize("exchange", ["indodax", "tokocrypto"])
def test_account_less_shadow_never_fills(exchange: str) -> None:
    config = _profile("shadow", exchange, "ccxt")
    assert live_venue_name(config) == exchange
    runtime, note = build_live_runtime("idr", source=IdrSource(exchange), with_cache=False)
    try:
        assert "shadow without an account" in note
        assert isinstance(runtime.venue, ShadowVenue)
        entry = spot_exchange(exchange)
        assert entry is not None
        assert runtime.venue.capabilities().native_stop is entry.native_stop
        result = runtime.oms.submit(_buy(exchange))

        assert result.decision.approved, result.reason
        record = runtime.oms.journal.order(result.order_id)  # type: ignore[arg-type]
        assert record is not None
        assert record.status == "EXPIRED"
        assert runtime.oms.journal.position(exchange, SYMBOL) is None
    finally:
        runtime.close()


def test_account_less_shadow_restarts_on_its_own_journal() -> None:
    _profile("shadow", "indodax", "ccxt")
    for _ in range(2):
        runtime, _note = build_live_runtime("idr", source=IdrSource(), with_cache=False)
        try:
            runtime.oms.submit(_buy())
        finally:
            runtime.close()


def test_live_micro_is_refused_at_runtime() -> None:
    venues = {"indodax": {"type": "ccxt", "exchange": "indodax"}}
    values = {"mode": "live_micro", "base_currency": "IDR", "equity_allocation": 100000000}
    config = TaosConfig.model_validate({**values, "venues": venues})
    init_profile("idr")
    with pytest.raises(RuntimeConfigError, match="adapter live belum ada; butuh akun & kunci API"):
        build_live_runtime("idr", config=config, source=IdrSource(), with_cache=False)
