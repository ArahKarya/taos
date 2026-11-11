"""F7-1: paper DEX (swap Jupiter) — fill dari quote ukuran order, impact, fee jaringan, no short."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import pytest

from taos.domain.onchain import Token
from taos.domain.types import Fill, PriceQuote, VenueAck
from taos.journal import db
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings
from taos.venues.base import OrderRequest, VenueBackoffError, VenueError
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


class _Reference:
    """Pasar acuan palsu: hanya harga SOL (untuk fee jaringan pasangan non-SOL)."""

    sol_bid = D(2)

    def candles(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("not used")

    def quote(self, symbol: str) -> PriceQuote:
        assert symbol == "SOL/USDT"
        return PriceQuote("binance", symbol, self.sol_bid, self.sol_bid, self.sol_bid, T0, T0)


class Clock:
    """Jam dinding dan monotonic bersama: jendela laju bergerak bersama waktu test."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return (self.now - T0).total_seconds()

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _later(venue: PaperDexVenue, clock: Clock, seconds: float) -> None:
    """Waktu berjalan; feed harga memperbarui quote seperti di runtime."""
    clock.advance(seconds)
    venue._dex.quote("SOL/USDC")  # type: ignore[attr-defined]  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[object]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield connection
    connection.close()


def _venue(
    conn: object, fake: FakeJupiter, clock: Clock | None = None, **kwargs: object
) -> PaperDexVenue:
    """Venue + sumber; quote SOL/USDC (dan JUP/USDC) sudah di cache seperti saat feed berjalan.

    Tanpa `clock`, jendela laju selalu kosong (monotonic maju 100 s per panggilan)."""
    ticks = iter(range(0, 10**9, 100))
    source = JupiterQuoteSource(TOKENS, _Reference(), client=fake.client(),  # type: ignore[arg-type]
                                clock=clock or (lambda: T0), sleep=lambda _s: None,
                                monotonic=clock.monotonic if clock else lambda: float(next(ticks)),
                                settings=JupiterSettings(quote_notional=D(10)))  # fmt: skip
    venue = PaperDexVenue(
        "jup", source, conn,  # type: ignore[arg-type]
        slippage_bps=int(kwargs.pop("slippage_bps", 50)),  # type: ignore[call-overload]
        emergency_slippage_pct=D(str(kwargs.pop("emergency", "3"))),
        priority_fee_lamports=50_000, clock=clock or (lambda: T0),
    )  # fmt: skip
    venue.seed_balance("USDC", D(1000))
    if kwargs.pop("warm", True):
        source.quote("SOL/USDC")
        source.quote("JUP/USDC")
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
    fake.impact_per_quote = D("0.004")  # jual 10 USDC -> 4% > 3%: hanya potongan yang muat
    partial = venue.place(_order("s2", side="sell", qty=D("0.1"), reduce_only=True))
    assert partial.status == "EXPIRED"
    order = venue.get_order("s2")
    assert order is not None
    assert order.filled_qty == D("0.06")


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
    fake = FakeJupiter()
    venue = _venue(conn, fake)
    fake.network_down = True

    with pytest.raises(VenueError) as caught:
        venue.place(_order())
    assert caught.value.transient


# --- review #132 -----------------------------------------------------------------------------


def _fills(venue: PaperDexVenue) -> tuple[Fill, ...]:
    return venue.fetch_fills(datetime(2026, 1, 1, tzinfo=UTC))


def _hold(venue: PaperDexVenue, fake: FakeJupiter, qty: str) -> None:
    impact = fake.impact_per_quote
    fake.impact_per_quote = D(0)
    assert venue.place(_order(f"hold-{qty}", qty=D(qty))).accepted
    fake.impact_per_quote = impact


def test_exhausted_order_lane_is_a_backoff_not_a_venue_error(conn: object) -> None:
    clock = Clock()
    fake = FakeJupiter(impact_per_quote=D(0))
    venue = _venue(conn, fake, clock)
    venue.place(_order("a", qty=D("0.1")))
    venue.place(_order("b", qty=D("0.1")))
    calls = fake.calls()

    with pytest.raises(VenueBackoffError):  # 2 slot order/10 s habis: gagal cepat, tidak tidur
        venue.place(_order("c", qty=D("0.1")))
    assert fake.calls() == calls
    clock.advance(10)
    assert venue.place(_order("c", qty=D("0.1"))).accepted


def test_no_fresh_quote_is_a_backoff(conn: object) -> None:
    fake = FakeJupiter()
    venue = _venue(conn, fake, warm=False)

    with pytest.raises(VenueBackoffError):
        venue.place(_order())
    assert fake.calls() == 0  # venue tidak pernah mengambil quote feed sendiri


def test_oversized_exit_fills_the_largest_chunk_within_the_bound(conn: object) -> None:
    fake = FakeJupiter(price=D(100), impact_per_quote=D("0.0002"))  # jual 200 USDC -> 4%
    venue = _venue(conn, fake, emergency="3")
    _hold(venue, fake, "2")

    ack = venue.place(_order("exit", side="sell", qty=D(2), reduce_only=True))

    assert ack.accepted
    assert ack.status == "EXPIRED"  # sebagian terisi, sisanya tidak (semantik market paper)
    order = venue.get_order("exit")
    assert order is not None
    assert order.filled_qty == D("1.2")  # 2 x 3/4 x 0.8; impact 2.4% <= 3%
    assert _bal(venue, "SOL") == D("0.8")


def test_refused_exit_backs_off_exponentially_without_requests(conn: object) -> None:
    clock = Clock()
    fake = FakeJupiter(price=D(100), impact_per_quote=D(0))
    venue = _venue(conn, fake, clock, emergency="3")
    _hold(venue, fake, "0.1")
    fake.impact_per_quote = D("0.09")  # jual 10 USDC -> 90%: potongan muat < min_notional
    _later(venue, clock, 10)

    refused = venue.place(_order("x1", side="sell", qty=D("0.1"), reduce_only=True))
    assert not refused.accepted
    assert "no exit chunk" in refused.reason
    calls = fake.calls()
    with pytest.raises(VenueBackoffError):
        venue.place(_order("x2", side="sell", qty=D("0.1"), reduce_only=True))
    assert fake.calls() == calls  # selama jeda tidak ada permintaan yang memakan budget

    _later(venue, clock, 10)  # > jeda pertama (2 s): dicoba lagi, gagal, jeda berlipat (4 s)
    assert not venue.place(_order("x3", side="sell", qty=D("0.1"), reduce_only=True)).accepted
    clock.advance(3)
    with pytest.raises(VenueBackoffError):
        venue.place(_order("x4", side="sell", qty=D("0.1"), reduce_only=True))

    fake.impact_per_quote = D(0)
    _later(venue, clock, 10)
    assert venue.place(_order("x5", side="sell", qty=D("0.1"), reduce_only=True)).accepted


def test_backoff_is_capped_at_thirty_seconds(conn: object) -> None:
    clock = Clock()
    fake = FakeJupiter(price=D(100), impact_per_quote=D(0))
    venue = _venue(conn, fake, clock)
    _hold(venue, fake, "0.1")
    fake.impact_per_quote = D("0.09")
    for attempt in range(7):  # jeda 2, 4, 8, 16, 30, 30 ...: 31 s selalu cukup
        _later(venue, clock, 31)
        ack = venue.place(_order(f"r{attempt}", side="sell", qty=D("0.1"), reduce_only=True))
        assert not ack.accepted
    clock.advance(29)
    with pytest.raises(VenueBackoffError):
        venue.place(_order("r-early", side="sell", qty=D("0.1"), reduce_only=True))


def test_exit_is_gated_on_price_impact_not_on_a_stale_mid(conn: object) -> None:
    fake = FakeJupiter(price=D(100), impact_per_quote=D(0))
    venue = _venue(conn, fake)
    _hold(venue, fake, "1")
    fake.price = D(50)  # crash: mid ter-cache masih 100

    exit_ack = venue.place(_order("crash-exit", side="sell", qty=D(1), reduce_only=True))
    assert exit_ack.accepted
    assert _fills(venue)[-1].price == D(50)

    fake.price = D(150)  # pembuka tetap menilai deviasi dari mid ter-cache (100)
    opening = venue.place(_order("spike-buy", qty=D("0.1")))
    assert not opening.accepted
    assert "price impact" in opening.reason


def test_fill_amount_must_match_the_requested_qty(conn: object) -> None:
    fake = FakeJupiter(impact_per_quote=D(0), exact_out_drift=-1)  # 1 lamport kurang
    venue = _venue(conn, fake)

    ack = venue.place(_order(qty=D("0.1")))

    assert not ack.accepted
    assert "does not match" in ack.reason
    assert _bal(venue, "USDC") == D(1000)


def test_journal_value_matches_balance_change_exactly(conn: object) -> None:
    fake = FakeJupiter(price=D("83.30"), impact_per_quote=D("0.0000123"))
    venue = _venue(conn, fake, slippage_bps=100)

    venue.place(_order("b", qty=D("0.3")))
    buy = _fills(venue)[-1]
    assert D(1000) - _bal(venue, "USDC") == buy.qty * buy.price + buy.fee
    usdc = _bal(venue, "USDC")
    venue.place(_order("s", side="sell", qty=D("0.3"), reduce_only=True))
    sell = _fills(venue)[-1]
    assert _bal(venue, "USDC") - usdc == sell.qty * sell.price - sell.fee
    assert buy.price == buy.price.quantize(D("1e-12"))


def test_duplicate_placed_during_the_quote_is_not_filled_twice(conn: object) -> None:
    fake = FakeJupiter(impact_per_quote=D(0))
    venue = _venue(conn, fake)
    original = venue._quote_swap  # pyright: ignore[reportPrivateUsage]
    nested: list[VenueAck] = []

    racing_done: list[bool] = []

    def racing(order: OrderRequest) -> object:
        if not racing_done:  # pemanggil kedua dengan client_order_id sama selesai lebih dulu
            racing_done.append(True)
            nested.append(venue.place(order))
        return original(order)

    venue._quote_swap = racing  # type: ignore[method-assign]
    ack = venue.place(_order(qty=D("0.1")))

    assert ack == nested[0]
    assert len(_fills(venue)) == 1
    assert _bal(venue, "SOL") == D("0.1")
