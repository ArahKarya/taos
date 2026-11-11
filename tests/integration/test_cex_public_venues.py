"""Bybit dan OKX sebagai venue data-publik (B50): paper, backtest, shadow tanpa akun, doctor."""

import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from taos.backtest.data import load_history
from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import VenueConfig
from taos.doctor import run_doctor
from taos.domain.types import OrderIntent
from taos.live_runtime import build_live_runtime
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.bybit_public import BybitPublicSource
from taos.marketdata.cache import MarketCache
from taos.marketdata.okx_public import OkxPublicSource
from taos.marketdata.public_rest import RateLimiter
from taos.marketdata.source import MarketDataError, MarketDataSource
from taos.runtime import (
    RuntimeConfigError,
    build_paper_runtime,
    paper_native_stop,
    public_source,
)
from taos.venues.shadow import ShadowVenue
from tests.integration.test_operator import FakeSource
from tests.unit.marketdata.test_okx_public import NOW, FakeOkxCandles

D = Decimal
PAPER = """equity_allocation: 1000
venues:
  paper: {{type: paper, exchange: {exchange}}}
risk:
  allowlist:
    paper: [BTC/USDT]
"""
LIVE = """mode: {mode}
equity_allocation: 300
venues:
  {exchange}: {{type: ccxt, exchange: {exchange}}}
risk:
  allowlist:
    {exchange}: [BTC/USDT, ETH/USDT]
"""


def _profile(text: str, name: str = "cex") -> ProfilePaths:
    paths = init_profile(name).paths
    paths.config.write_text(text, encoding="utf-8")
    os.chmod(paths.env, 0o600)
    return paths


def _source_of(runtime: object) -> MarketDataSource:
    return vars(vars(runtime)["market"])["_source"]


# --- paper dan backtest: sumber dipilih dari exchange ------------------------------------------


@pytest.mark.parametrize(
    ("exchange", "kind", "host"),
    [("bybit", BybitPublicSource, "api.bybit.com"), ("okx", OkxPublicSource, "www.okx.com"),
     ("binance", BinancePublicSource, "data-api.binance.vision")],
)  # fmt: skip
def test_public_source_follows_paper_exchange(exchange: str, kind: type, host: str) -> None:
    config = load_config(_profile(PAPER.format(exchange=exchange)).config)
    source = public_source(config)
    assert isinstance(source, kind)
    assert host in str(vars(vars(source).get("_rest", source)).get("_base_url"))


def test_paper_venue_base_url_overrides_the_default() -> None:
    text = PAPER.format(exchange="okx").replace(
        "exchange: okx}", "exchange: okx, base_url: 'https://my.okx.example'}"
    )
    source = public_source(load_config(_profile(text).config))
    assert vars(vars(source)["_rest"])["_base_url"] == "https://my.okx.example"


def test_native_stop_emulated_for_bybit_and_okx_only_when_supported() -> None:
    assert paper_native_stop("bybit")
    assert paper_native_stop("okx")
    assert paper_native_stop("binance")
    assert paper_native_stop(None)
    assert not paper_native_stop("kraken")


@pytest.mark.parametrize("exchange", ["bybit", "okx"])
def test_paper_runtime_on_public_exchange(exchange: str) -> None:
    _profile(PAPER.format(exchange=exchange))
    runtime = build_paper_runtime("cex", source=FakeSource(), with_cache=False)
    try:
        assert runtime.venue.capabilities().native_stop
        intent = OrderIntent(venue="paper", symbol="BTC/USDT", side="buy", type="market",
                             qty=D("0.15"), attached_stop_loss=D(97))  # fmt: skip
        result = runtime.oms.submit(intent)
        assert result.decision.approved, result.reason
    finally:
        runtime.close()


def test_paper_runtime_without_injected_source_uses_exchange_source() -> None:
    _profile(PAPER.format(exchange="bybit"))
    runtime = build_paper_runtime("cex", with_cache=False, reconcile_on_start=False)
    try:
        assert isinstance(_source_of(runtime), BybitPublicSource)
    finally:
        runtime.close()


def test_backtest_history_pages_from_okx(tmp_path: Path) -> None:
    first = NOW.replace(minute=0) - 250 * timedelta(hours=1)
    server = FakeOkxCandles(first, NOW.replace(minute=0))
    source = OkxPublicSource(client=httpx.Client(transport=httpx.MockTransport(server)),
                             clock=lambda: NOW, limiter=RateLimiter(0))  # fmt: skip
    cache = MarketCache.open(tmp_path / "market.duckdb")
    try:
        end = first + 240 * timedelta(hours=1)
        candles = load_history(cache, source, "BTC/USDT", "1h", start=first, end=end)
        assert len(candles) == 240
        assert all(c.closed and c.venue == "okx" for c in candles)
        again = load_history(cache, source, "BTC/USDT", "1h", start=first, end=end)
        assert again == candles
    finally:
        cache.close()


# --- shadow tanpa akun dan penolakan live_micro -----------------------------------------------


@pytest.mark.parametrize("exchange", ["bybit", "okx"])
def test_shadow_uses_public_data_and_never_fills(exchange: str) -> None:
    _profile(LIVE.format(mode="shadow", exchange=exchange))
    runtime, note = build_live_runtime("cex", source=FakeSource(), with_cache=False)
    try:
        assert isinstance(runtime.venue, ShadowVenue)
        assert f"real {exchange} public prices" in note
        intent = OrderIntent(venue=exchange, symbol="BTC/USDT", side="buy", type="market",
                             qty=D("0.055"), attached_stop_loss=D(97))  # fmt: skip
        result = runtime.oms.submit(intent)
        assert result.decision.approved, result.reason
        record = runtime.oms.journal.order(result.order_id)  # type: ignore[arg-type]
        assert record is not None
        assert record.status == "EXPIRED"
        assert runtime.venue.balances()["USDT"].total == D(300)
        assert runtime.oms.journal.position(exchange, "BTC/USDT") is None
    finally:
        runtime.close()


def test_shadow_without_injected_source_picks_okx() -> None:
    _profile(LIVE.format(mode="shadow", exchange="okx"))
    runtime, _note = build_live_runtime("cex", with_cache=False, reconcile_on_start=False)
    try:
        assert isinstance(_source_of(runtime), OkxPublicSource)
    finally:
        runtime.close()


@pytest.mark.parametrize("exchange", ["bybit", "okx"])
def test_live_micro_on_public_only_exchange_is_refused(exchange: str) -> None:
    _profile(LIVE.format(mode="live_micro", exchange=exchange))
    with pytest.raises(RuntimeConfigError, match="adapter live belum ada; butuh akun & kunci API"):
        build_live_runtime("cex", source=FakeSource(), with_cache=False)


# --- doctor ------------------------------------------------------------------------------------


class _Blocked(FakeSource):
    def quote(self, symbol: str):  # type: ignore[no-untyped-def]
        raise MarketDataError("Bybit returned 403: access denied (B19)", transient=False)


class _Missing(FakeSource):
    def market_rules(self, symbol: str):  # type: ignore[no-untyped-def]
        if symbol == "ETH/USDT":
            raise MarketDataError("unknown Bybit spot symbol ETH/USDT", transient=False)
        return super().market_rules(symbol)


def _factory(source: MarketDataSource, seen: list[tuple[str, str | None]]):  # type: ignore[no-untyped-def]
    def make(venue: VenueConfig, base_url: str | None) -> MarketDataSource:
        seen.append((str(venue.exchange), base_url))
        return source

    return make


def test_doctor_live_checks_public_endpoint_and_allowlist() -> None:
    _profile(LIVE.format(mode="shadow", exchange="bybit"))
    seen: list[tuple[str, str | None]] = []
    report = run_doctor("cex", live=True, public_factory=_factory(FakeSource(), seen),
                        llm_http=httpx.Client(transport=httpx.MockTransport(
                            lambda _r: httpx.Response(200, json={"data": []}))))  # fmt: skip
    checks = {c.name: c for c in report.checks}
    check = checks["bybit:public (bybit)"]
    assert check.status == "ok"
    assert "BTC/USDT tick" in check.detail
    assert "ETH/USDT tick" in check.detail
    assert seen == [("bybit", None)]
    assert "venue_live" not in checks  # bukan "paper only"


@pytest.mark.parametrize(("source", "needle"), [(_Blocked(), "403"), (_Missing(), "ETH/USDT")])
def test_doctor_live_reports_blocked_or_missing_symbol(source: FakeSource, needle: str) -> None:
    _profile(LIVE.format(mode="shadow", exchange="bybit"))
    report = run_doctor("cex", live=True, public_factory=_factory(source, []),
                        llm_http=httpx.Client(transport=httpx.MockTransport(
                            lambda _r: httpx.Response(200, json={"data": []}))))  # fmt: skip
    check = {c.name: c for c in report.checks}["bybit:public (bybit)"]
    assert check.status == "fail"
    assert needle in check.detail
    assert check.fix is not None
    assert "B19" in check.fix


def test_doctor_offline_flags_live_micro_without_adapter() -> None:
    _profile(LIVE.format(mode="live_micro", exchange="okx"))
    check = {c.name: c for c in run_doctor("cex").checks}["okx:live_adapter"]
    assert check.status == "fail"
    assert "adapter live belum ada" in check.detail


def test_doctor_paper_profile_on_okx_has_no_adapter_failure() -> None:
    _profile(PAPER.format(exchange="okx"))
    names = {c.name for c in run_doctor("cex").checks}
    assert not any(name.endswith(":live_adapter") for name in names)
