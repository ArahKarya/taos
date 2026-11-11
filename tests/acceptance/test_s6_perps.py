"""S6 (F6-6 #108): profil paper perps memakai data publik Hyperliquid lewat `taos run` runtime.

Short berleverage dengan stop, funding masuk PnL, R11/R12 menolak, panic menutup short. Data
pasar lewat `HyperliquidPublicSource` dengan transport tiruan (tanpa jaringan).
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from taos.config.profile import init_profile
from taos.domain.types import OrderIntent
from taos.marketdata.hyperliquid_public import HyperliquidPublicSource
from taos.oms.panic import enforce
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.venues.paper_perp import PaperPerpVenue

D = Decimal
SYMBOL = "BTC/USDC:USDC"
CONFIG = """\
base_currency: USDC
equity_allocation: 1000
venues:
  paper: {type: paper, exchange: hyperliquid, market: perp}
risk:
  allowlist:
    paper: ["BTC/USDC:USDC"]
"""


class HyperliquidStub:
    """Endpoint `info` tiruan: harga bisa digeser, funding positif (long membayar short)."""

    def __init__(self) -> None:
        self.mid = D(100)
        self.funding = D("0.0001")

    def handle(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        body = getattr(self, f"_{payload['type']}")(payload)
        return httpx.Response(200, content=json.dumps(body).encode())

    def _metaAndAssetCtxs(self, _p: dict[str, Any]) -> object:  # noqa: N802 - nama API
        universe = [{"name": "BTC", "szDecimals": 3, "maxLeverage": 40}]
        return [{"universe": universe}, [{"funding": str(self.funding), "markPx": str(self.mid)}]]

    def _l2Book(self, _p: dict[str, Any]) -> object:  # noqa: N802 - nama API
        bid, ask = self.mid - D("0.05"), self.mid + D("0.05")
        now = int(datetime.now(UTC).timestamp() * 1000)
        return {"coin": "BTC", "time": now,
                "levels": [[{"px": str(bid), "sz": "1000", "n": 9}],
                           [{"px": str(ask), "sz": "1000", "n": 9}]]}  # fmt: skip

    def _candleSnapshot(self, p: dict[str, Any]) -> object:  # noqa: N802 - nama API
        req = p["req"]
        hour = 3_600_000
        first = req["startTime"] // hour * hour
        rows = []
        for t in range(first, req["endTime"] - hour, hour):
            m = self.mid
            rows.append({"t": t, "o": str(m), "h": str(m + 1), "l": str(m - 1), "c": str(m),
                         "v": "10"})  # fmt: skip
        return rows


@pytest.fixture
def stub() -> HyperliquidStub:
    return HyperliquidStub()


@pytest.fixture
def runtime(stub: HyperliquidStub) -> Iterator[TradingRuntime]:
    paths = init_profile("hl-perps-paper").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    client = httpx.Client(transport=httpx.MockTransport(stub.handle))
    source = HyperliquidPublicSource(client=client, sleep=lambda _s: None)
    built = build_paper_runtime("hl-perps-paper", source=source, with_cache=False)
    built.feed.poll_once()
    built.guardian_feed.poll_once()
    yield built
    built.close()


def _short(runtime: TradingRuntime, *, leverage: str = "2", stop: str = "103") -> Any:
    intent = OrderIntent(venue="paper", symbol=SYMBOL, side="sell", type="market", qty=D("0.2"),
                         attached_stop_loss=D(stop), leverage=D(leverage),
                         created_at=datetime.now(UTC))  # fmt: skip
    return runtime.oms.submit(intent)


def _settle(runtime: TradingRuntime) -> None:
    runtime.feed.poll_once()
    runtime.guardian_feed.poll_once()
    runtime.venue.process_market()  # type: ignore[attr-defined]
    runtime.oms.sync()
    runtime.guardian.tick()


def test_runtime_uses_the_perps_paper_venue(runtime: TradingRuntime) -> None:
    assert isinstance(runtime.venue, PaperPerpVenue)
    assert runtime.venue.balances()["USDC"].free == D(1000)
    assert runtime.market.funding_rate(SYMBOL) == D("0.0001")


def test_short_with_stop_funding_and_stop_out(
    runtime: TradingRuntime, stub: HyperliquidStub
) -> None:
    opened = _short(runtime)
    assert opened.accepted, opened.reason
    _settle(runtime)  # funding jam ini: short menerima
    position = runtime.oms.journal.position("paper", SYMBOL)
    assert position is not None
    assert (position.qty, position.leverage) == (D("-0.2"), D(2))
    assert position.liquidation_price is not None
    assert position.liquidation_price > D(103)  # stop tersentuh sebelum likuidasi
    funding = runtime.connection.execute(
        "SELECT amount FROM perp_events WHERE kind = 'funding'").fetchall()  # fmt: skip
    assert funding
    assert D(funding[0][0]) > 0

    stub.mid = D(104)
    _settle(runtime)

    closed = runtime.oms.journal.position("paper", SYMBOL)
    assert closed is not None
    assert closed.qty == 0
    assert closed.realized_pnl < 0


def test_risk_refuses_too_much_leverage_and_a_stop_past_liquidation(
    runtime: TradingRuntime,
) -> None:
    too_much = _short(runtime, leverage="5")
    past_liq = _short(runtime, leverage="3", stop="140")  # likuidasi short 3x ~133

    assert too_much.decision.failed_check == "R11"
    assert past_liq.decision.failed_check == "R12"


def test_panic_closes_the_short(runtime: TradingRuntime) -> None:
    assert _short(runtime).accepted
    runtime.oms.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

    enforce(runtime.oms)
    _settle(runtime)

    position = runtime.oms.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert isinstance(runtime.venue, PaperPerpVenue)
    assert SYMBOL not in runtime.venue.perp_positions()


def test_quotes_never_pass_through_float(runtime: TradingRuntime) -> None:
    quote = runtime.market.quote(SYMBOL)
    assert quote is not None
    assert all(isinstance(v, Decimal) for v in (quote.bid, quote.ask, quote.last))
    assert timedelta(0) <= datetime.now(UTC) - quote.source_ts < timedelta(minutes=1)
