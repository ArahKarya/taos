"""F6-2 (#104): aturan akun PaperPerpVenue (margin isolated, reduce_only, leverage, funding)."""

from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from taos.journal import db
from taos.venues.base import OrderRequest
from taos.venues.paper_perp import PaperPerpVenue
from tests.integration.oms.stack import SYMBOL, Book, Clock

D = Decimal


class CappedBook(Book):
    def market_rules(self, symbol: str):  # type: ignore[no-untyped-def]
        return replace(super().market_rules(symbol), max_leverage=D(3))


@pytest.fixture
def venue(tmp_path: Path) -> Iterator[PaperPerpVenue]:
    conn = db.open_database(tmp_path / "trades.db", "trades", check_same_thread=False)
    clock = Clock()
    built = PaperPerpVenue("hl", CappedBook(clock), conn, clock=clock)
    built.seed_balance("USDT", D(100))
    yield built
    conn.close()


def order(cid: str, side: str, qty: str, **kw: object) -> OrderRequest:
    return OrderRequest(cid, SYMBOL, side, kw.pop("type", "market"), D(qty), **kw)  # type: ignore[arg-type]


def test_market_short_locks_margin_and_charges_fee(venue: PaperPerpVenue) -> None:
    ack = venue.place(order("a", "sell", "1", leverage=D(2)))

    assert ack.status == "FILLED"
    usdt = venue.balances()["USDT"]
    assert usdt.locked == D("49.995")  # 99.99 / 2
    assert usdt.free == D(100) - D("49.995") - D("99.99") * D("0.00045")
    assert venue.perp_positions()[SYMBOL].qty == D(-1)


@pytest.mark.parametrize(
    ("request_", "reason"),
    [
        (order("x", "sell", "1", leverage=D(5)), "leverage 5 outside"),
        (order("x", "buy", "1", reduce_only=True), "does not reduce"),
        (order("x", "sell", "100", leverage=D(1)), "insufficient USDT margin"),
    ],
)
def test_opening_rejections(venue: PaperPerpVenue, request_: OrderRequest, reason: str) -> None:
    ack = venue.place(request_)

    assert ack.status == "VENUE_REJECTED"
    assert reason in ack.reason


def test_against_position_needs_reduce_only_and_same_leverage(venue: PaperPerpVenue) -> None:
    venue.place(order("a", "sell", "0.5", leverage=D(2)))

    flip = venue.place(order("b", "buy", "1"))
    other_leverage = venue.place(order("c", "sell", "0.1", leverage=D(3)))
    too_big = venue.place(order("d", "buy", "0.6", reduce_only=True))
    ok = venue.place(order("e", "buy", "0.5", reduce_only=True))

    assert [a.status for a in (flip, other_leverage, too_big)] == ["VENUE_REJECTED"] * 3
    assert ok.status == "FILLED"
    assert SYMBOL not in venue.perp_positions()
    assert venue.balances()["USDT"].locked == 0  # margin dilepas saat posisi ditutup


def test_limit_opening_reserves_then_fills_later(venue: PaperPerpVenue) -> None:
    book = venue._source  # pyright: ignore[reportPrivateUsage]
    ack = venue.place(order("a", "buy", "0.5", type="limit", limit_price=D(99), leverage=D(2)))
    assert ack.status == "SUBMITTED"
    reserved = venue.balances()["USDT"].locked
    assert reserved > D("24.75")  # margin + fee + cadangan

    book.bid, book.ask = D("98.90"), D("98.95")  # type: ignore[attr-defined]
    venue.process_market()

    assert venue.get_order("a").status == "FILLED"  # type: ignore[union-attr]
    position = venue.perp_positions()[SYMBOL]
    assert position.qty == D("0.5")
    assert venue.balances()["USDT"].locked == position.margin  # sisa kunci order dilepas


def test_funding_beyond_free_balance_comes_out_of_margin(venue: PaperPerpVenue) -> None:
    venue.place(order("a", "buy", "0.99", leverage=D(1)))  # hampir seluruh collateral jadi margin
    book = venue._source  # pyright: ignore[reportPrivateUsage]
    book.funding = D("0.01")  # type: ignore[attr-defined]  # long membayar ~1 USDT

    venue.process_market()

    position = venue.perp_positions()[SYMBOL]
    assert venue.balances()["USDT"].free == 0
    assert position.margin < D("0.99") * D("100.01")
    events = venue.fetch_perp_events(Clock().now.replace(year=2000))
    assert [e.kind for e in events] == ["funding"]
    assert events[0].amount < 0


def test_leverage_that_liquidates_immediately_is_refused(venue: PaperPerpVenue) -> None:
    book = venue._source  # pyright: ignore[reportPrivateUsage]
    book.market_rules = lambda s: replace(Book.market_rules(book, s), max_leverage=None)  # type: ignore[method-assign]

    ack = venue.place(order("x", "sell", "0.1", leverage=D(250)))

    assert "liquidated immediately" in ack.reason


def test_gap_through_liquidation_loses_at_most_the_margin(venue: PaperPerpVenue) -> None:
    venue.place(order("a", "sell", "0.5", leverage=D(2)))  # margin ~25
    venue.place(order("s", "buy", "0.5", type="stop_market", trigger_price=D(101),
                      reduce_only=True))  # fmt: skip
    free_before = venue.balances()["USDT"].free
    book = venue._source  # pyright: ignore[reportPrivateUsage]
    book.bid, book.ask = D(300), D("300.02")  # type: ignore[attr-defined]  # gap jauh

    venue.process_market()

    usdt = venue.balances()["USDT"]
    assert SYMBOL not in venue.perp_positions()
    assert usdt.locked == 0
    assert usdt.free >= free_before  # rugi tidak memakan collateral bebas lain
