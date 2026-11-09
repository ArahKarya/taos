"""Adapter Binance spot (F3-1) di atas tiruan REST: tanpa float, idempoten, error bersih."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import ccxt
import pytest

from taos.venues.base import OrderRequest, PartialFillsError, VenueBackoffError, VenueError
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

    assert fill.venue_fill_id == "BTCUSDT:1"  # id trade Binance hanya unik per simbol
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
        # -1006/-1000: Binance tidak tahu apakah order dieksekusi -> tidak pasti, bukan ditolak.
        (ccxt.OperationFailed('binance {"code":-1006,"msg":"Execution status unknown"}'), True),
        (ccxt.OperationFailed('binance {"code":-1000,"msg":"An unknown error occurred"}'), True),
        (ccxt.BadResponse("binance returned malformed json"), True),
        (ccxt.ExchangeError('binance {"code":-9999,"msg":"something new"}'), True),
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


def test_timestamp_rejection_resyncs_the_clock_and_retries_once() -> None:
    fake = FakeBinance()
    fake.fail_next = ccxt.InvalidNonce('binance {"code":-1021,"msg":"Timestamp ahead"}')

    ack = _venue(fake).place(_buy())

    assert ack.accepted
    assert fake.resyncs == 1
    assert len(fake.trades) == 1  # tepat satu order


def test_unknown_status_is_never_reported_as_alive() -> None:
    fake = FakeBinance()
    venue = _venue(fake)
    venue.place(_buy())
    fake.orders["taos-aa-bb-e1"]["status"] = "SOMETHING_NEW"

    with pytest.raises(VenueError) as caught:
        venue.get_order("taos-aa-bb-e1")
    assert caught.value.transient


def test_fills_are_paginated_past_one_page() -> None:
    from taos.venues import binance  # noqa: PLC0415

    fake = FakeBinance(usdt="100000")
    venue = _venue(fake)
    for i in range(5):
        venue.place(_buy(cid=f"taos-aa-bb-e{i}", qty="0.01"))
    original = binance.PAGE
    binance.PAGE = 2
    try:
        fills = venue.fetch_fills(datetime(2020, 1, 1, tzinfo=UTC))
    finally:
        binance.PAGE = original
    assert len(fills) == 5
    assert len({f.venue_fill_id for f in fills}) == 5


def test_transient_error_while_mapping_a_fill_fails_the_sync() -> None:
    fake = FakeBinance()
    _venue(fake).place(_buy())
    fresh = _venue(fake)  # setelah restart: orderId belum dipetakan
    original = fake.private_get_order

    def flaky(params):  # type: ignore[no-untyped-def]
        # Error sementara biasa (429 kini memicu backoff; lihat test backoff di bawah).
        raise ccxt.RequestTimeout("binance GET /api/v3/order timed out")

    fake.private_get_order = flaky  # type: ignore[method-assign]
    with pytest.raises(VenueError) as caught:
        fresh.fetch_fills(datetime(2020, 1, 1, tzinfo=UTC))
    assert caught.value.transient
    fake.private_get_order = original  # type: ignore[method-assign]
    assert len(fresh.fetch_fills(datetime(2020, 1, 1, tzinfo=UTC))) == 1


def test_capabilities_degrade_to_guardian_when_rules_fail() -> None:
    fake = FakeBinance()
    fake.fail_next = ccxt.ExchangeNotAvailable("binance 503")

    assert _venue(fake).capabilities().native_stop is False


def test_tradable_status_never_blocks_an_exit_because_of_an_outage() -> None:
    from datetime import timedelta  # noqa: PLC0415

    class Clock:
        now = datetime(2026, 11, 8, tzinfo=UTC)

        def __call__(self) -> datetime:
            return self.now

    clock = Clock()
    fake = FakeBinance()
    venue = BinanceVenue("binance", fake, (SYMBOL,), clock=clock)
    assert venue.is_tradable(SYMBOL)
    clock.now += timedelta(minutes=11)
    fake.fail_next = ccxt.ExchangeNotAvailable("binance 503")
    assert venue.is_tradable(SYMBOL)  # status basi < 1 jam masih dipakai
    assert venue.market_rules(SYMBOL).lot_size == D("0.00001")
    clock.now += timedelta(hours=2)
    fake.fail_next = ccxt.ExchangeNotAvailable("binance 503")
    assert venue.is_tradable(SYMBOL)  # tanpa data: penutupan tetap dicoba (jual ditolak = aman)


def test_symbol_marked_not_trading_blocks_closes() -> None:
    fake = FakeBinance()
    original = fake.public_get_exchangeinfo

    def halted(params):  # type: ignore[no-untyped-def]
        info = original(params)
        info["symbols"][0]["status"] = "BREAK"  # type: ignore[index]
        return info

    fake.public_get_exchangeinfo = halted  # type: ignore[method-assign]
    assert not _venue(fake).is_tradable(SYMBOL)


def test_fills_resume_from_the_scan_cursor_and_isolate_symbols() -> None:
    fake = FakeBinance()
    venue = BinanceVenue("binance", fake, (SYMBOL, "ETH/USDT"))
    venue.place(_buy())
    epoch = datetime(1970, 1, 1, tzinfo=UTC)

    first = venue.fetch_fills(epoch)
    calls = fake.trade_calls
    second = venue.fetch_fills(epoch)

    assert len(first) == len(second) == 1
    assert fake.trade_calls - calls <= 2  # satu jendela per simbol, bukan 30 hari lagi


def test_same_millisecond_trades_across_a_page_boundary_are_kept() -> None:
    from taos.venues import binance  # noqa: PLC0415

    fake = FakeBinance(usdt="100000")
    venue = _venue(fake)
    for i in range(5):
        venue.place(_buy(cid=f"taos-aa-bb-e{i}", qty="0.01"))
    for trade in fake.trades:
        trade["time"] = fake.trades[0]["time"]  # satu sweep, satu milidetik

    original = binance.PAGE
    binance.PAGE = 2
    try:
        fills = venue.fetch_fills(datetime(2020, 1, 1, tzinfo=UTC))
    finally:
        binance.PAGE = original
    assert len(fills) == 5


def test_unknown_status_after_an_accepted_post_is_treated_as_live() -> None:
    fake = FakeBinance()
    original = fake.private_post_order

    def odd(params):  # type: ignore[no-untyped-def]
        body = original(params)
        body["status"] = "NEW_STATUS_FROM_THE_FUTURE"  # type: ignore[index]
        return body

    fake.private_post_order = odd  # type: ignore[method-assign]
    ack = _venue(fake).place(_buy())
    assert ack.accepted
    assert ack.status == "SUBMITTED"


def test_withdraw_check_does_not_hide_transient_errors() -> None:
    fake = FakeBinance()
    fake.fail_next = ccxt.RequestTimeout("binance timeout")
    with pytest.raises(VenueError):
        _venue(fake).withdrawals_enabled()


def test_errors_carry_no_exception_chain() -> None:
    fake = FakeBinance()
    fake.fail_next = ccxt.ExchangeNotAvailable(
        "binance GET " + "https://api.binance.com/x?signature=s"
    )
    with pytest.raises(VenueError) as caught:
        _venue(fake).balances()
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None


# --- review silang #64: backoff rate limit --------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 9, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_rate_limit_slows_polling_but_lets_orders_and_cancels_through() -> None:
    # 429 = peringatan: polling ditahan 30 s, tetapi penutupan/stop/cancel tetap bisa dikirim
    # (review #64, N2). Kalau tidak, satu 429 berujung guardian gagal menutup -> kill switch.
    fake = FakeBinance()
    clock = _Clock()
    venue = BinanceVenue("binance", fake, (SYMBOL,), clock=clock)
    fake.fail_next = ccxt.RateLimitExceeded('binance {"code":-1003,"msg":"Too many requests"}')
    with pytest.raises(VenueError):
        venue.balances()

    with pytest.raises(VenueBackoffError, match="backing off"):
        venue.balances()
    ack = venue.place(_buy())
    assert ack.accepted
    assert venue.cancel(ack.client_order_id).client_order_id == ack.client_order_id

    clock.now += timedelta(seconds=30)
    assert "USDT" in venue.balances()


def test_ip_ban_blocks_everything_without_sending() -> None:
    fake = FakeBinance()
    clock = _Clock()
    venue = BinanceVenue("binance", fake, (SYMBOL,), clock=clock)
    fake.fail_next = ccxt.DDoSProtection("binance 418 I'm a teapot")
    with pytest.raises(VenueError):
        venue.balances()

    fake.fail_next = RuntimeError("binance must not be called during an IP ban")
    with pytest.raises(VenueBackoffError, match="backing off"):
        venue.balances()
    with pytest.raises(VenueBackoffError, match="backing off"):
        venue.place(_buy())
    assert fake.fail_next is not None  # tidak ada request yang terkirim

    fake.fail_next = None
    clock.now += timedelta(seconds=120)
    assert venue.place(_buy()).accepted


def test_partial_fill_failure_returns_what_was_read_and_says_so() -> None:
    # Review #64: satu simbol gagal tidak boleh terlihat seperti 'semua fill sudah ditarik'.
    fake = FakeBinance()
    venue = BinanceVenue("binance", fake, (SYMBOL, "ETH/USDT"))
    venue.place(_buy())
    original = fake.private_get_mytrades

    def eth_fails(params):  # type: ignore[no-untyped-def]
        if params["symbol"] == "ETHUSDT":
            raise ccxt.RequestTimeout("binance GET /api/v3/myTrades timed out")
        return original(params)

    fake.private_get_mytrades = eth_fails  # type: ignore[method-assign]
    with pytest.raises(PartialFillsError) as caught:
        venue.fetch_fills(datetime(1970, 1, 1, tzinfo=UTC))

    assert caught.value.transient
    assert [f.symbol for f in caught.value.fills] == [SYMBOL]
