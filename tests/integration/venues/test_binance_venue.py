"""Adapter Binance spot (F3-1) di atas tiruan REST: tanpa float, idempoten, error bersih."""

from datetime import UTC, datetime
from decimal import Decimal

import ccxt
import pytest

from taos.venues.base import OrderRequest, VenueError
from taos.venues.binance import BinanceVenue
from tests.integration.venues.fake_binance import FakeBinance

D = Decimal
SYMBOL = "BTC/USDT"


def _venue(fake: FakeBinance) -> BinanceVenue:
    return BinanceVenue("binance", fake, (SYMBOL,))


def _buy(cid: str = "taos-aa-bb-e1", qty: str = "0.1") -> OrderRequest:
    return OrderRequest(cid, SYMBOL, "buy", "market", D(qty))


def test_market_rules_are_exact_decimals_from_exchange_info() -> None:
    rules = _venue(FakeBinance()).market_rules(SYMBOL)

    assert (rules.tick_size, rules.lot_size, rules.min_qty, rules.min_notional) == (
        D("0.01"), D("0.00001"), D("0.00001"), D("5"),
    )  # fmt: skip
    assert rules.base == "BTC"


def test_native_stop_follows_allowed_order_types() -> None:
    assert _venue(FakeBinance()).capabilities().native_stop
    plain = FakeBinance(order_types=("LIMIT", "MARKET"))
    assert not _venue(plain).capabilities().native_stop


def test_order_parameters_are_strings_never_floats() -> None:
    fake = FakeBinance()
    _venue(fake).place(_buy())

    [sent] = fake.posted
    assert all(not isinstance(v, float) for v in sent.values())
    assert sent["quantity"] == "0.1"
    assert sent["newClientOrderId"] == "taos-aa-bb-e1"


def test_market_buy_fill_with_base_fee() -> None:
    fake = FakeBinance()
    venue = _venue(fake)

    ack = venue.place(_buy())
    [fill] = venue.fetch_fills(datetime(2020, 1, 1, tzinfo=UTC))

    assert ack.accepted
    assert ack.status == "FILLED"
    assert fill.client_order_id == "taos-aa-bb-e1"
    assert (fill.qty, fill.price, fill.fee, fill.fee_asset) == (
        D("0.1"),
        D(100),
        D("0.0001"),
        "BTC",
    )
    assert venue.balances()["BTC"].free == D("0.0999")


def test_stop_uses_stop_loss_limit_with_buffer_below_trigger() -> None:
    fake = FakeBinance()
    venue = _venue(fake)
    venue.place(_buy())

    stop = OrderRequest("taos-aa-bb-s1", SYMBOL, "sell", "stop_market", D("0.0999"),
                        trigger_price=D("97.00"), reduce_only=True)  # fmt: skip
    ack = venue.place(stop)

    sent = fake.posted[-1]
    assert ack.accepted
    assert sent["type"] == "STOP_LOSS_LIMIT"
    assert sent["stopPrice"] == "97"
    assert sent["price"] == "94.09"  # 97 x (1 - 3%), dibulatkan ke bawah untuk jual
    order = venue.get_order("taos-aa-bb-s1")
    assert order is not None
    assert order.type == "stop_market"
    assert order.trigger_price == D(97)


def test_duplicate_client_order_id_returns_the_existing_order() -> None:
    fake = FakeBinance()
    venue = _venue(fake)
    venue.place(_buy())

    again = venue.place(_buy())

    assert again.accepted
    assert again.status == "FILLED"
    assert len(fake.trades) == 1


def test_insufficient_funds_is_a_clean_rejection_without_the_signed_url() -> None:
    ack = _venue(FakeBinance(usdt="1")).place(_buy())

    assert not ack.accepted
    assert ack.status == "VENUE_REJECTED"
    assert "insufficient" in ack.reason.lower()
    assert "signature" not in ack.reason
    assert "KEYKEY" not in ack.reason


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (ccxt.RequestTimeout("binance timeout"), True),
        (ccxt.RateLimitExceeded('binance {"code":-1003,"msg":"Too many requests"}'), True),
        (ccxt.ExchangeNotAvailable("binance 503"), True),
        (ccxt.InvalidNonce('binance {"code":-1021,"msg":"Timestamp outside recvWindow"}'), True),
        (ccxt.AuthenticationError('binance {"code":-2015,"msg":"Invalid API-key"}'), False),
    ],
)
def test_errors_are_classified(error: Exception, transient: bool) -> None:
    fake = FakeBinance()
    fake.fail_next = error

    with pytest.raises(VenueError) as caught:
        _venue(fake).place(_buy())

    assert caught.value.transient is transient
    assert "KEYKEY" not in str(caught.value)


def test_cancel_and_open_orders() -> None:
    fake = FakeBinance()
    venue = _venue(fake)
    venue.place(OrderRequest("taos-aa-bb-s1", SYMBOL, "sell", "stop_market", D("0.01"),
                             trigger_price=D(90)))  # fmt: skip
    assert [o.client_order_id for o in venue.open_orders()] == ["taos-aa-bb-s1"]

    ack = venue.cancel("taos-aa-bb-s1")
    again = venue.cancel("taos-aa-bb-s1")

    assert ack.accepted
    assert ack.status == "CANCELLED"
    assert not again.accepted
    assert venue.open_orders() == ()


def test_lookup_after_restart_finds_the_symbol() -> None:
    fake = FakeBinance()
    _venue(fake).place(_buy())

    fresh = _venue(fake)  # proses baru: tidak tahu simbol order ini
    order = fresh.get_order("taos-aa-bb-e1")

    assert order is not None
    assert order.status == "FILLED"
    [fill] = fresh.fetch_fills(datetime(2020, 1, 1, tzinfo=UTC))
    assert fill.client_order_id == "taos-aa-bb-e1"


def test_trades_outside_taos_are_not_adopted() -> None:
    fake = FakeBinance()
    venue = _venue(fake)
    venue.place(_buy())
    fake.orders["web-manual"] = {**fake.orders["taos-aa-bb-e1"], "clientOrderId": "web-manual",
                                 "orderId": 1}  # fmt: skip
    fake.trades.append({**fake.trades[0], "id": 99, "orderId": 1})

    fills = _venue(fake).fetch_fills(datetime(2020, 1, 1, tzinfo=UTC))

    assert [f.client_order_id for f in fills] == ["taos-aa-bb-e1"]


def test_withdraw_permission_check() -> None:
    fake = FakeBinance()
    assert _venue(fake).withdrawals_enabled() is False
    fake.withdrawals = True
    assert _venue(fake).withdrawals_enabled() is True
    fake.withdrawals = None  # testnet: endpoint tidak ada
    assert _venue(fake).withdrawals_enabled() is None


def test_stop_loss_market_type_is_preferred_when_allowed() -> None:
    fake = FakeBinance(order_types=("LIMIT", "MARKET", "STOP_LOSS", "STOP_LOSS_LIMIT"))
    _venue(fake).place(OrderRequest("taos-aa-bb-s1", SYMBOL, "sell", "stop_market", D("0.01"),
                                    trigger_price=D(90)))  # fmt: skip
    assert fake.posted[-1]["type"] == "STOP_LOSS"
    assert "price" not in fake.posted[-1]


def test_unsupported_orders_are_rejected_locally() -> None:
    plain = FakeBinance(order_types=("LIMIT", "MARKET"))
    stop = _venue(plain).place(OrderRequest("taos-aa-bb-s1", SYMBOL, "sell", "stop_market",
                                            D("0.01"), trigger_price=D(90)))  # fmt: skip
    take_profit = _venue(plain).place(OrderRequest("taos-aa-bb-t1", SYMBOL, "sell",
                                                   "take_profit_market", D("0.01"),
                                                   trigger_price=D(120)))  # fmt: skip
    assert not stop.accepted
    assert "no stop" in stop.reason
    assert not take_profit.accepted
    assert plain.posted == []


def test_limit_order_and_unknown_symbol() -> None:
    fake = FakeBinance()
    venue = _venue(fake)
    ack = venue.place(OrderRequest("taos-aa-bb-l1", SYMBOL, "buy", "limit", D("0.01"),
                                   limit_price=D("95.50")))  # fmt: skip
    assert ack.accepted
    assert fake.posted[-1]["timeInForce"] == "GTC"
    assert fake.posted[-1]["price"] == "95.5"
    assert venue.is_tradable(SYMBOL)
    fake.fail_next = ccxt.BadSymbol('binance {"code":-1121,"msg":"Invalid symbol."}')
    assert not BinanceVenue("binance", fake, ("XYZ/USDT",)).is_tradable("XYZ/USDT")


def test_cancel_of_an_unknown_order() -> None:
    ack = _venue(FakeBinance()).cancel("taos-never-placed")
    assert not ack.accepted


def test_unexpected_library_errors_are_transient_venue_errors() -> None:
    fake = FakeBinance()
    fake.fail_next = RuntimeError("socket closed")
    with pytest.raises(VenueError) as caught:
        _venue(fake).balances()
    assert caught.value.transient
