"""F7-1: paper DEX (swap Jupiter) — fill dari quote ukuran order, impact, fee jaringan, no short."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import httpx
import pytest

from taos.domain.onchain import Token
from taos.journal import db
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings
from taos.venues.base import OrderRequest, VenueError
from taos.venues.paper_dex import PaperDexVenue
from tests.unit.marketdata.jupiter_fake import JUP_MINT, SOL_MINT, USDC_MINT, FakeJupiter

D = Decimal
T0 = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
FEE_SOL = D("0.000055")  # 5000 dasar + 50000 prioritas lamport
TOKENS = {
    "SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"),
    "USDC": Token("USDC", USDC_MINT, 6),
    "JUP": Token("JUP", JUP_MINT, 6, "JUP/USDT"),
}


class _NoCandles:
    def candles(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("not used")


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[object]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield connection
    connection.close()


def _venue(conn: object, fake: FakeJupiter, **kwargs: object) -> PaperDexVenue:
    source = JupiterQuoteSource(TOKENS, _NoCandles(), client=fake.client(),  # type: ignore[arg-type]
                                clock=lambda: T0, sleep=lambda _s: None,
                                settings=JupiterSettings(quote_notional=D(10)))  # fmt: skip
    venue = PaperDexVenue(
        "jup", source, conn,  # type: ignore[arg-type]
        slippage_bps=int(kwargs.pop("slippage_bps", 50)),  # type: ignore[call-overload]
        emergency_slippage_pct=D(str(kwargs.pop("emergency", "3"))),
        priority_fee_lamports=50_000, clock=lambda: T0,
    )  # fmt: skip
    venue.seed_balance("USDC", D(1000))
    return venue


def _order(cid: str = "c1", **overrides: object) -> OrderRequest:
    values: dict[str, object] = {"client_order_id": cid, "symbol": "SOL/USDC", "side": "buy",
                                 "type": "market", "qty": D("1.5")}  # fmt: skip
    values.update(overrides)
    return OrderRequest(**values)  # type: ignore[arg-type]


def _bal(venue: PaperDexVenue, asset: str) -> Decimal:
    balance = venue.balances().get(asset)
    return balance.free if balance else D(0)


def _fee_usdc(price: Decimal) -> Decimal:
    return (FEE_SOL * price).quantize(D("0.000001"), rounding=ROUND_CEILING)


def test_capabilities_have_no_native_stop(conn: object) -> None:
    caps = _venue(conn, FakeJupiter()).capabilities()

    assert not caps.native_stop
    assert not caps.perp


def test_buy_fills_from_exact_out_quote_for_order_size(conn: object) -> None:
    fake = FakeJupiter(price=D(100), impact_per_quote=D("0.00001"))
    venue = _venue(conn, fake)

    ack = venue.place(_order(qty=D("1.5")))

    assert ack.accepted
    assert ack.status == "FILLED"
    swap = fake.requests[-1].url.params
    assert (swap["swapMode"], swap["amount"], swap["outputMint"]) == ("ExactOut", "1500000000",
                                                                      SOL_MINT)  # fmt: skip
    spent = D(150) * (1 + D("0.0015"))  # impact 150 x 0.00001
    (fill,) = venue.fetch_fills(datetime(2026, 1, 1, tzinfo=UTC))
    assert fill.qty == D("1.5")
    assert fill.price == spent / D("1.5")
    assert (fill.fee, fill.fee_asset) == (_fee_usdc(fill.price), "USDC")
    assert _bal(venue, "SOL") == D("1.5")
    assert _bal(venue, "USDC") == D(1000) - spent - fill.fee


def test_sell_fills_from_exact_in_quote(conn: object) -> None:
    fake = FakeJupiter(price=D(100), impact_per_quote=D(0))
    venue = _venue(conn, fake)
    venue.place(_order("b1", qty=D(2)))
    usdc = _bal(venue, "USDC")

    ack = venue.place(_order("s1", side="sell", qty=D(2), reduce_only=True))

    assert ack.status == "FILLED"
    swap = fake.requests[-1].url.params
    assert (swap["swapMode"], swap["inputMint"], swap["amount"]) == ("ExactIn", SOL_MINT,
                                                                     "2000000000")  # fmt: skip
    fill = venue.fetch_fills(datetime(2026, 1, 1, tzinfo=UTC))[-1]
    assert fill.price == D(100)
    assert _bal(venue, "SOL") == 0
    assert _bal(venue, "USDC") == usdc + D(200) - _fee_usdc(D(100))


def test_opening_swap_refused_when_impact_exceeds_slippage_bps(conn: object) -> None:
    fake = FakeJupiter(price=D(100), impact_per_quote=D("0.0001"))  # 150 USDC -> 1.5%
    venue = _venue(conn, fake, slippage_bps=50)

    ack = venue.place(_order(qty=D("1.5")))

    assert not ack.accepted
    assert "price impact" in ack.reason
    assert _bal(venue, "USDC") == D(1000)
    assert _bal(venue, "SOL") == 0


def test_reducing_swap_uses_emergency_bound(conn: object) -> None:
    fake = FakeJupiter(price=D(100), impact_per_quote=D(0))
    venue = _venue(conn, fake, slippage_bps=50, emergency="3")
    venue.place(_order("b1", qty=D("1.5")))
    fake.impact_per_quote = D("0.0001")  # jual 150 USDC -> 1.5%: > 0.5% tetapi < 3%

    assert venue.place(_order("s1", side="sell", qty=D("1.5"), reduce_only=True)).accepted

    venue.place(_order("b2", qty=D("0.1")))  # 10 USDC -> 0.1%: lolos
    fake.impact_per_quote = D("0.004")  # jual 10 USDC -> 4% > 3%
    refused = venue.place(_order("s2", side="sell", qty=D("0.1"), reduce_only=True))
    assert not refused.accepted
    assert "price impact" in refused.reason


def test_selling_more_than_held_is_refused_without_quote(conn: object) -> None:
    fake = FakeJupiter()
    venue = _venue(conn, fake)
    calls = fake.calls()

    ack = venue.place(_order(side="sell", qty=D(1)))

    assert not ack.accepted
    assert "short" in ack.reason
    assert fake.calls() == calls  # tidak ada quote untuk order yang pasti ditolak


@pytest.mark.parametrize("kind", ["limit", "stop_market", "take_profit_market"])
def test_only_market_swaps(conn: object, kind: str) -> None:
    venue = _venue(conn, FakeJupiter())

    ack = venue.place(_order(type=kind, limit_price=D(90), trigger_price=D(90)))

    assert not ack.accepted
    assert "market" in ack.reason


def test_qty_below_lot_is_refused(conn: object) -> None:
    venue = _venue(conn, FakeJupiter())

    ack = venue.place(_order(qty=D("1.0000000005")))

    assert not ack.accepted


def test_insufficient_quote_balance(conn: object) -> None:
    venue = _venue(conn, FakeJupiter(price=D(100), impact_per_quote=D(0)), slippage_bps=1000)

    ack = venue.place(_order(qty=D(11)))

    assert not ack.accepted
    assert "insufficient USDC" in ack.reason


def test_same_client_order_id_is_idempotent(conn: object) -> None:
    fake = FakeJupiter(impact_per_quote=D(0))
    venue = _venue(conn, fake)

    first = venue.place(_order(qty=D("0.1")))
    calls = fake.calls()
    again = venue.place(_order(qty=D("0.1")))

    assert first == again
    assert fake.calls() == calls
    assert len(venue.fetch_fills(datetime(2026, 1, 1, tzinfo=UTC))) == 1


def test_network_fee_for_non_sol_base_is_valued_with_sol_quote(conn: object) -> None:
    fake = FakeJupiter(price=D(2), impact_per_quote=D(0))  # semua non-USDC = 2 USDC
    venue = _venue(conn, fake)

    ack = venue.place(_order(symbol="JUP/USDC", qty=D(10)))

    assert ack.accepted
    (fill,) = venue.fetch_fills(datetime(2026, 1, 1, tzinfo=UTC))
    assert fill.fee == _fee_usdc(D(2))
    assert fill.fee_asset == "USDC"


def test_route_errors_and_rate_limits_map_to_venue_errors(conn: object) -> None:
    fake = FakeJupiter(impact_per_quote=D(0))
    venue = _venue(conn, fake)
    venue.place(_order("warm", qty=D("0.1")))  # quote acuan masuk cache

    fake.statuses = [429, 429, 429]
    with pytest.raises(VenueError) as transient:
        venue.place(_order("c2", qty=D("0.1")))
    assert transient.value.transient

    fake.statuses = [400]
    with pytest.raises(VenueError) as permanent:
        venue.place(_order("c3", qty=D("0.1")))
    assert not permanent.value.transient
    assert venue.get_order("c3") is None  # tidak ada yang tersimpan: aman dikirim ulang


def test_is_tradable_uses_cached_quote(conn: object) -> None:
    venue = _venue(conn, FakeJupiter())

    assert venue.is_tradable("SOL/USDC")
    assert not venue.is_tradable("BONK/USDC")


def test_network_error_is_transient(conn: object) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    fake = FakeJupiter()
    fake.handle = boom  # type: ignore[method-assign]
    venue = _venue(conn, fake)

    with pytest.raises(VenueError) as caught:
        venue.place(_order())
    assert caught.value.transient
