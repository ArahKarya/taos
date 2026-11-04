from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from taos.domain.types import MarketRules, OrderBook
from taos.journal import db
from taos.venues.base import OrderRequest, VenueCapabilities, VenueError
from taos.venues.paper import PaperVenue

D = Decimal
T0 = datetime(2026, 11, 4, tzinfo=UTC)
RULES = MarketRules(
    "BTC/USDT", "BTC", "USDT", tick_size=D("0.01"), lot_size=D("0.0001"),
    min_qty=D("0.0001"), min_notional=D(5),
)  # fmt: skip


class FakeSource:
    venue = "binance"

    def __init__(self) -> None:
        self.books: dict[str, OrderBook] = {}
        self.set_book(bids=[("100", "1"), ("99", "2")], asks=[("101", "1"), ("102", "2")])

    def set_book(self, *, bids: list[tuple[str, str]], asks: list[tuple[str, str]]) -> None:
        self.books["BTC/USDT"] = OrderBook(
            "binance",
            "BTC/USDT",
            tuple((D(p), D(q)) for p, q in bids),
            tuple((D(p), D(q)) for p, q in asks),
            T0,
            T0,
        )

    def order_book(self, symbol: str, depth: int = 20) -> OrderBook:
        del depth
        return self.books[symbol]

    def market_rules(self, symbol: str) -> MarketRules:
        if symbol != "BTC/USDT":
            raise KeyError(symbol)
        return RULES


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[object]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield connection
    connection.close()


def _venue(conn: object, source: FakeSource, **kwargs: object) -> PaperVenue:
    venue = PaperVenue(
        "paper",
        source,
        conn,  # type: ignore[arg-type]
        capabilities=kwargs.pop("capabilities", VenueCapabilities(native_stop=True)),  # type: ignore[arg-type]
        fee_bps=D(kwargs.pop("fee_bps", 10)),  # type: ignore[arg-type]
        clock=lambda: T0,
    )
    venue.seed_balance("USDT", D(1000))
    return venue


def _order(cid: str = "c1", **overrides: object) -> OrderRequest:
    values: dict[str, object] = {
        "client_order_id": cid, "symbol": "BTC/USDT", "side": "buy", "type": "market",
        "qty": D("0.5"),
    }  # fmt: skip
    values.update(overrides)
    return OrderRequest(**values)  # type: ignore[arg-type]


def _bal(venue: PaperVenue, asset: str) -> Decimal:
    balance = venue.balances().get(asset)
    return balance.total if balance else D(0)


# --- market --------------------------------------------------------------------------------


def test_market_buy_fills_at_ask_with_fee_in_base(conn: object) -> None:
    source = FakeSource()
    venue = _venue(conn, source)

    ack = venue.place(_order(qty=D("0.5")))

    assert ack.accepted
    assert ack.status == "FILLED"
    (fill,) = venue.fetch_fills(T0 - timedelta(seconds=1))
    assert (fill.price, fill.qty, fill.fee_asset) == (D(101), D("0.5"), "BTC")
    assert fill.fee == D("0.0005")  # 10 bps dari 0.5 BTC
    assert _bal(venue, "USDT") == D(1000) - D("50.5")
    assert _bal(venue, "BTC") == D("0.4995")


def test_market_order_sweeps_levels(conn: object) -> None:
    venue = _venue(conn, FakeSource())

    venue.place(_order(qty=D("1.5")))

    fills = venue.fetch_fills(T0 - timedelta(seconds=1))
    assert [(f.price, f.qty) for f in fills] == [(D(101), D(1)), (D(102), D("0.5"))]


def test_market_order_beyond_depth_is_partial_then_expired(conn: object) -> None:
    venue = _venue(conn, FakeSource(), fee_bps=0)
    venue.seed_balance("USDT", D(10_000))

    ack = venue.place(_order(qty=D(5)))

    assert ack.status == "EXPIRED"
    order = venue.get_order("c1")
    assert order is not None
    assert order.filled_qty == D(3)


def test_market_sell_fee_in_quote(conn: object) -> None:
    venue = _venue(conn, FakeSource())
    venue.seed_balance("BTC", D(1))

    venue.place(_order(side="sell", qty=D("0.5")))

    (fill,) = venue.fetch_fills(T0 - timedelta(seconds=1))
    assert (fill.price, fill.fee_asset, fill.fee) == (D(100), "USDT", D("0.05"))
    assert _bal(venue, "USDT") == D(1000) + D(50) - D("0.05")
    assert _bal(venue, "BTC") == D("0.5")


def test_insufficient_funds_rejected(conn: object) -> None:
    venue = _venue(conn, FakeSource())

    ack = venue.place(_order(side="sell", qty=D(1)))

    assert not ack.accepted
    assert ack.status == "VENUE_REJECTED"
    assert "insufficient" in ack.reason


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"qty": D("0.00005")}, "lot"),
        ({"symbol": "ETH/USDT"}, "unknown symbol"),
        ({"qty": D("0.0001")}, "min_notional"),
        ({"type": "limit", "limit_price": D("100.005")}, "tick"),
    ],
)
def test_invalid_orders_rejected(conn: object, overrides: dict[str, Any], fragment: str) -> None:
    ack = _venue(conn, FakeSource()).place(_order(**overrides))

    assert not ack.accepted
    assert fragment in ack.reason


def test_place_is_idempotent_per_client_order_id(conn: object) -> None:
    venue = _venue(conn, FakeSource())

    first = venue.place(_order())
    second = venue.place(_order())

    assert first == second
    assert len(venue.fetch_fills(T0 - timedelta(seconds=1))) == 1


# --- limit ---------------------------------------------------------------------------------


def test_resting_limit_fills_when_price_crosses(conn: object) -> None:
    source = FakeSource()
    venue = _venue(conn, source)

    ack = venue.place(_order(type="limit", limit_price=D(95), qty=D(1)))
    assert ack.status == "SUBMITTED"
    assert venue.balances()["USDT"].locked == D(95)

    source.set_book(bids=[("94", "5")], asks=[("94.5", "0.4"), ("95", "5")])
    venue.process_market()

    order = venue.get_order("c1")
    assert order is not None
    assert order.status == "FILLED"
    fills = venue.fetch_fills(T0 - timedelta(seconds=1))
    assert [(f.price, f.qty) for f in fills] == [(D("94.5"), D("0.4")), (D(95), D("0.6"))]
    assert venue.balances()["USDT"].locked == D(0)


def test_marketable_limit_fills_immediately_up_to_limit(conn: object) -> None:
    venue = _venue(conn, FakeSource())

    ack = venue.place(_order(type="limit", limit_price=D(101), qty=D(2)))

    assert ack.status == "PARTIALLY_FILLED"  # hanya level 101 yang <= limit
    order = venue.get_order("c1")
    assert order is not None
    assert order.filled_qty == D(1)


def test_cancel_unlocks_funds(conn: object) -> None:
    venue = _venue(conn, FakeSource())
    venue.place(_order(type="limit", limit_price=D(90), qty=D(1)))

    ack = venue.cancel("c1")

    assert ack.status == "CANCELLED"
    assert venue.balances()["USDT"].locked == D(0)
    assert venue.open_orders() == ()


def test_cancel_unknown_order(conn: object) -> None:
    ack = _venue(conn, FakeSource()).cancel("nope")

    assert not ack.accepted
    assert "unknown" in ack.reason


# --- stop ----------------------------------------------------------------------------------


def test_native_stop_market_triggers(conn: object) -> None:
    source = FakeSource()
    venue = _venue(conn, source)
    venue.seed_balance("BTC", D(1))
    venue.place(_order(side="sell", type="stop_market", trigger_price=D(98), qty=D(1)))

    venue.process_market()
    order = venue.get_order("c1")
    assert order is not None
    assert order.status == "SUBMITTED"

    source.set_book(bids=[("97.5", "5")], asks=[("97.6", "5")])
    venue.process_market()

    order = venue.get_order("c1")
    assert order is not None
    assert order.status == "FILLED"
    assert venue.fetch_fills(T0 - timedelta(seconds=1))[0].price == D("97.5")


def test_stop_limit_becomes_limit_after_trigger(conn: object) -> None:
    source = FakeSource()
    venue = _venue(conn, source)
    venue.seed_balance("BTC", D(1))
    venue.place(
        _order(side="sell", type="stop_limit", trigger_price=D(98), limit_price=D(97), qty=D(1))
    )

    source.set_book(bids=[("96", "5")], asks=[("96.1", "5")])  # trigger, tapi di bawah limit
    venue.process_market()
    order = venue.get_order("c1")
    assert order is not None
    assert order.filled_qty == 0

    source.set_book(bids=[("97.2", "5")], asks=[("97.3", "5")])
    venue.process_market()
    order = venue.get_order("c1")
    assert order is not None
    assert order.status == "FILLED"


def test_stops_rejected_without_native_stop(conn: object) -> None:
    venue = _venue(conn, FakeSource(), capabilities=VenueCapabilities(native_stop=False))
    venue.seed_balance("BTC", D(1))

    ack = venue.place(_order(side="sell", type="stop_market", trigger_price=D(98), qty=D(1)))

    assert not ack.accepted
    assert "stop" in ack.reason
    assert not venue.capabilities().native_stop


def test_take_profit_triggers_upwards(conn: object) -> None:
    source = FakeSource()
    venue = _venue(conn, source)
    venue.seed_balance("BTC", D(1))
    venue.place(_order(side="sell", type="take_profit_market", trigger_price=D(110), qty=D(1)))

    source.set_book(bids=[("111", "5")], asks=[("111.1", "5")])
    venue.process_market()

    order = venue.get_order("c1")
    assert order is not None
    assert order.status == "FILLED"


# --- kegagalan dan persistensi -------------------------------------------------------------


def test_injected_failures(conn: object) -> None:
    venue = _venue(conn, FakeSource())
    venue.fail_next("place", times=2)

    for _ in range(2):
        with pytest.raises(VenueError, match="injected") as exc_info:
            venue.place(_order())
        assert exc_info.value.transient
    assert venue.place(_order()).accepted


def test_state_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "trades.db"
    first = db.open_database(path, "trades")
    venue = _venue(first, FakeSource())
    venue.place(_order(type="limit", limit_price=D(90), qty=D(1), client_order_id="c9"))
    venue.place(_order(cid="c2"))
    first.close()

    second = db.open_database(path, "trades")
    try:
        reopened = PaperVenue("paper", FakeSource(), second, capabilities=VenueCapabilities(True))
        assert [o.client_order_id for o in reopened.open_orders()] == ["c9"]
        assert reopened.balances()["USDT"].locked == D(90)
        assert len(reopened.fetch_fills(T0 - timedelta(seconds=1))) == 1
        reopened.seed_balance("USDT", D(5))  # seed hanya berlaku sekali
        assert reopened.balances()["USDT"].total == D(1000) - D("50.5")
    finally:
        second.close()


# --- properti ------------------------------------------------------------------------------

orders = st.lists(
    st.tuples(
        st.sampled_from(["buy", "sell"]),
        st.sampled_from(["market", "limit"]),
        st.decimals(min_value=D("0.0001"), max_value=D(20), places=4),
        st.decimals(min_value=D(90), max_value=D(110), places=2),
    ),
    max_size=25,
)


@settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(orders)
def test_balances_never_negative(
    conn: object, sequence: list[tuple[str, str, Decimal, Decimal]]
) -> None:
    connection = db.open_database(Path(":memory:"), "trades")
    try:
        venue = _venue(connection, FakeSource())
        for i, (side, kind, qty, price) in enumerate(sequence):
            extra = {"limit_price": price} if kind == "limit" else {}
            venue.place(_order(cid=f"p{i}", side=side, type=kind, qty=qty, **extra))
            if i % 3 == 0:
                venue.process_market()
        for balance in venue.balances().values():
            assert balance.free >= 0
            assert balance.locked >= 0
    finally:
        connection.close()
    del conn
