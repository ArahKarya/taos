"""Adapter Hyperliquid perps (F6L-1) di atas tiruan klien CCXT: tanpa float, idempoten, aman."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

import ccxt
import pytest

from taos.domain.types import OrderType, Side
from taos.venues import hyperliquid
from taos.venues.base import OrderRequest, PerpVenue, VenueError
from taos.venues.hyperliquid import HyperliquidVenue
from taos.venues.hyperliquid_codec import cloid_of
from tests.integration.venues.fake_hyperliquid import ACCOUNT, NOW_MS, SECRET, FakeHyperliquid

D = Decimal
BTC = "BTC/USDC:USDC"
DOGE = "DOGE/USDC:USDC"
NOW = datetime.fromtimestamp(NOW_MS / 1000, tz=UTC)
EPOCH = datetime(2020, 1, 1, tzinfo=UTC)
CID = "taos-1a2b3c-0123456789ab-e1"
STOP_CID = "taos-1a2b3c-0123456789ab-s1"

Json = dict[str, object]


def _venue(fake: FakeHyperliquid, sleeps: list[int] | None = None) -> HyperliquidVenue:
    record = sleeps if sleeps is not None else []
    return HyperliquidVenue(
        "hyperliquid", fake, account_address=ACCOUNT, clock=lambda: NOW, slippage_pct=D(5),
        sleep=record.append,
    )  # fmt: skip


def _order(  # noqa: PLR0913 - variasi order untuk test
    cid: str = CID,
    *,
    symbol: str = BTC,
    side: Side = "buy",
    kind: OrderType = "market",
    qty: str = "0.001",
    limit: str | None = None,
    trigger: str | None = None,
    reduce_only: bool = False,
    leverage: str | None = "3",
) -> OrderRequest:
    return OrderRequest(
        cid, symbol, side, kind, D(qty), D(limit) if limit else None,
        D(trigger) if trigger else None, reduce_only, D(leverage) if leverage else None,
    )  # fmt: skip


def _orders(fake: FakeHyperliquid) -> list[Json]:
    return [cast("Json", cast("list[object]", a["orders"])[0]) for a in fake.actions
            if a["type"] == "order"]  # fmt: skip


def _position(coin: str, szi: str, *, kind: str = "isolated", value: int = 3) -> Json:
    return {
        "coin": coin, "szi": szi, "leverage": {"type": kind, "value": value, "rawUsd": "-1.0"},
        "entryPx": "75602.7", "positionValue": "189.73341", "unrealizedPnl": "-0.02959",
        "returnOnEquity": "-0.0031", "liquidationPx": "50401.8", "marginUsed": "63.24",
        "maxLeverage": 40, "cumFunding": {"allTime": "0.0", "sinceOpen": "0.0",
                                          "sinceChange": "0.0"},
    }  # fmt: skip


# --- kontrak dan aturan pasar ------------------------------------------------------------


def test_capabilities_and_perp_protocol() -> None:
    venue = _venue(FakeHyperliquid())
    caps = venue.capabilities()

    assert (caps.native_stop, caps.reduce_only_native, caps.cancel_on_disconnect, caps.perp) == (
        True, True, True, True,
    )  # fmt: skip
    assert isinstance(venue, PerpVenue)


def test_market_rules_from_meta() -> None:
    rules = _venue(FakeHyperliquid()).market_rules(BTC)

    assert (rules.lot_size, rules.tick_size, rules.max_leverage) == (D("0.00001"), D("0.1"), D(40))
    assert (rules.base, rules.quote) == ("BTC", "USDC")


def test_unknown_or_delisted_asset_is_not_tradable() -> None:
    venue = _venue(FakeHyperliquid())

    assert venue.is_tradable(BTC)
    assert not venue.is_tradable("OLD/USDC:USDC")
    assert not venue.is_tradable("NOPE/USDC:USDC")
    with pytest.raises(VenueError) as info:
        venue.market_rules("NOPE/USDC:USDC")
    assert not info.value.transient
    assert isinstance(info.value, KeyError)  # snapshot builder melewati simbol ini (fail-closed)


def test_unknown_asset_order_is_certainly_rejected() -> None:
    fake = FakeHyperliquid()
    ack = _venue(fake).place(_order(symbol="NOPE/USDC:USDC"))

    assert (ack.accepted, ack.status) == (False, "VENUE_REJECTED")
    assert "unknown" in ack.reason
    assert fake.actions == []


# --- order: harga, qty, leverage ---------------------------------------------------------


def test_market_order_is_aggressive_ioc_limit_with_rounded_price() -> None:
    fake = FakeHyperliquid()
    venue = _venue(fake)

    ack = venue.place(_order(qty="0.0012345678"))

    [wire] = _orders(fake)
    # mid 75602.5 x 1.05 = 79382.625 -> 5 angka penting, beli dibulatkan turun
    assert wire["p"] == "79382"
    assert wire["s"] == "0.00123"  # floor ke 10^-5
    assert wire["t"] == {"limit": {"tif": "Ioc"}}
    assert (wire["a"], wire["b"], wire["r"]) == (1, True, False)
    assert wire["c"] == cloid_of(CID)
    assert (ack.accepted, ack.status) == (True, "FILLED")


def test_market_sell_rounds_up_below_mid() -> None:
    fake = FakeHyperliquid()
    _venue(fake).place(_order(symbol=DOGE, side="sell", qty="300.7", leverage="2"))

    [wire] = _orders(fake)
    # 0.0683275 x 0.95 = 0.064911125 -> 6 desimal (5 angka penting), jual dibulatkan naik
    assert (wire["p"], wire["s"], wire["b"]) == ("0.064912", "300", False)


def test_limit_order_is_gtc_and_safely_rounded() -> None:
    fake = FakeHyperliquid()
    ack = _venue(fake).place(_order(kind="limit", limit="75000.55"))

    [wire] = _orders(fake)
    assert wire["t"] == {"limit": {"tif": "Gtc"}}
    assert wire["p"] == "75000"
    assert (ack.accepted, ack.status, ack.venue_order_id) == (True, "SUBMITTED", "9000")


def test_qty_below_one_lot_is_rejected_without_sending() -> None:
    fake = FakeHyperliquid()
    ack = _venue(fake).place(_order(qty="0.000001"))

    assert (ack.accepted, ack.status) == (False, "VENUE_REJECTED")
    assert "qty" in ack.reason
    assert fake.actions == []


def test_leverage_is_set_isolated_before_opening_order() -> None:
    fake = FakeHyperliquid()
    _venue(fake).place(_order(leverage="3"))

    kinds = [a["type"] for a in fake.actions]
    assert kinds == ["updateLeverage", "order"]
    assert fake.actions[0] == {"type": "updateLeverage", "asset": 1, "isCross": False,
                               "leverage": 3}  # fmt: skip


def test_non_integer_leverage_is_certainly_rejected() -> None:
    fake = FakeHyperliquid()
    ack = _venue(fake).place(_order(leverage="2.5"))

    assert (ack.accepted, ack.status) == (False, "VENUE_REJECTED")
    assert "integer" in ack.reason
    assert fake.actions == []


def test_leverage_above_venue_max_is_rejected() -> None:
    fake = FakeHyperliquid()
    ack = _venue(fake).place(_order(leverage="41"))

    assert not ack.accepted
    assert fake.actions == []


def test_matching_isolated_position_skips_leverage_update() -> None:
    fake = FakeHyperliquid()
    fake.positions = [_position("BTC", "0.002", value=3)]
    _venue(fake).place(_order(leverage="3"))

    assert [a["type"] for a in fake.actions] == ["order"]


def test_leverage_differing_from_open_position_is_rejected() -> None:
    fake = FakeHyperliquid()
    fake.positions = [_position("BTC", "0.002", value=5)]
    ack = _venue(fake).place(_order(leverage="3"))

    assert not ack.accepted
    assert "differs" in ack.reason
    cross = FakeHyperliquid()
    cross.positions = [_position("BTC", "0.002", kind="cross", value=3)]
    assert "cross" in _venue(cross).place(_order(leverage="3")).reason


def test_reduce_only_close_does_not_touch_leverage() -> None:
    fake = FakeHyperliquid()
    fake.positions = [_position("BTC", "0.002", value=3)]
    _venue(fake).place(_order(side="sell", qty="0.002", reduce_only=True, leverage=None))

    [wire] = _orders(fake)
    assert [a["type"] for a in fake.actions] == ["order"]
    assert wire["r"] is True


def test_leverage_update_rejection_blocks_the_order() -> None:
    fake = FakeHyperliquid()
    fake.fail["updateLeverage"] = ccxt.InvalidOrder(
        'hyperliquid {"status":"err","response":"Invalid leverage value"}'
    )
    ack = _venue(fake).place(_order())

    assert (ack.accepted, ack.status) == (False, "VENUE_REJECTED")
    assert "leverage" in ack.reason.lower()
    assert _orders(fake) == []


# --- stop native -------------------------------------------------------------------------


def test_native_stop_is_reduce_only_market_trigger() -> None:
    fake = FakeHyperliquid()
    order = _order(STOP_CID, side="sell", kind="stop_market", qty="0.002",
                   trigger="70000.37", reduce_only=True, leverage=None)  # fmt: skip
    ack = _venue(fake).place(order)

    [wire] = _orders(fake)
    # stop jual (melindungi long) dibulatkan naik: terpicu lebih awal
    assert wire["t"] == {"trigger": {"isMarket": True, "triggerPx": "70001", "tpsl": "sl"}}
    assert wire["r"] is True
    assert wire["c"] == cloid_of(STOP_CID)
    assert [a["type"] for a in fake.actions] == ["order"]  # tanpa updateLeverage
    assert ack.accepted


def test_short_stop_rounds_down_and_take_profit_uses_tp() -> None:
    fake = FakeHyperliquid()
    venue = _venue(fake)
    venue.place(_order(STOP_CID, side="buy", kind="stop_market", trigger="80000.9",
                       reduce_only=True, leverage=None))  # fmt: skip
    venue.place(_order("taos-1a2b3c-0123456789ab-t1", side="sell", kind="take_profit_market",
                       trigger="90000.9", reduce_only=True, leverage=None))  # fmt: skip

    stop, take = _orders(fake)
    assert cast("Json", stop["t"])["trigger"] == {"isMarket": True, "triggerPx": "80000",
                                                  "tpsl": "sl"}  # fmt: skip
    assert cast("Json", take["t"])["trigger"] == {"isMarket": True, "triggerPx": "90001",
                                                  "tpsl": "tp"}  # fmt: skip


def test_stop_limit_uses_limit_price() -> None:
    fake = FakeHyperliquid()
    _venue(fake).place(_order(STOP_CID, side="sell", kind="stop_limit", trigger="70000",
                              limit="69500.04", reduce_only=True, leverage=None))  # fmt: skip

    [wire] = _orders(fake)
    assert wire["p"] == "69501"
    assert cast("Json", wire["t"])["trigger"] == {"isMarket": False, "triggerPx": "70000",
                                                  "tpsl": "sl"}  # fmt: skip


def test_opening_trigger_order_is_rejected() -> None:
    fake = FakeHyperliquid()
    ack = _venue(fake).place(_order(STOP_CID, kind="stop_market", trigger="80000"))

    assert not ack.accepted
    assert "reduce_only" in ack.reason


# --- idempotensi dan kepastian -----------------------------------------------------------


def test_place_queries_cloid_first_and_never_resends() -> None:
    fake = FakeHyperliquid()
    venue = _venue(fake)
    venue.place(_order(kind="limit", limit="75000"))

    again = venue.place(_order(kind="limit", limit="75000"))
    fresh = _venue(fake).place(_order(kind="limit", limit="75000"))  # setelah restart

    assert len(_orders(fake)) == 1
    assert (again.accepted, again.status, fresh.status) == (True, "SUBMITTED", "SUBMITTED")
    status_queries = [c for c in fake.info_calls if c["type"] == "orderStatus"]
    assert status_queries[0]["oid"] == cloid_of(CID)


def test_lost_reply_is_resolved_by_cloid_lookup_without_resend() -> None:
    fake = FakeHyperliquid()
    sleeps: list[int] = []
    fake.lose_reply = True

    ack = _venue(fake, sleeps).place(_order())

    assert (ack.accepted, ack.status) == (True, "FILLED")
    assert len(_orders(fake)) == 1
    assert len(fake.fills) == 1
    assert sleeps == [1]


def test_in_flight_order_landing_late_is_adopted() -> None:
    fake = FakeHyperliquid()
    sleeps: list[int] = []
    fake.land_after = 2  # terlihat baru pada lookup kedua setelah timeout

    ack = _venue(fake, sleeps).place(_order(kind="limit", limit="75000"))

    assert (ack.accepted, ack.status, ack.venue_order_id) == (True, "SUBMITTED", "9000")
    assert len(_orders(fake)) == 1
    assert sleeps == [1, 1]


def test_order_not_landing_after_lookups_stays_uncertain_and_is_not_resent() -> None:
    fake = FakeHyperliquid()
    sleeps: list[int] = []
    fake.land_after = 9

    with pytest.raises(VenueError) as info:
        _venue(fake, sleeps).place(_order(kind="limit", limit="75000"))

    assert info.value.transient
    assert sleeps == [1, 1, 1]
    assert len(_orders(fake)) == 1


def test_parse_failure_after_accepted_send_is_uncertain() -> None:
    fake = FakeHyperliquid()
    fake.reply = {"filled": {"totalSz": "garbage", "avgPx": "75602.5", "oid": 9000}}

    with pytest.raises(VenueError) as info:
        _venue(fake).place(_order())
    assert info.value.transient


def test_get_order_does_not_remember_ids_it_did_not_place() -> None:
    venue = _venue(FakeHyperliquid())
    for i in range(50):
        assert venue.get_order(f"manual-{i}") is None

    assert vars(venue)["_foreign"] == {}


def test_leverage_timeout_is_uncertain_and_sends_no_order() -> None:
    fake = FakeHyperliquid()
    fake.fail["updateLeverage"] = ccxt.RequestTimeout("timeout")

    with pytest.raises(VenueError) as info:
        _venue(fake).place(_order())
    assert info.value.transient
    assert _orders(fake) == []


@pytest.mark.parametrize(
    "error",
    [
        ccxt.InsufficientFunds(
            'hyperliquid {"status":"ok","response":{"type":"order","data":{"statuses":'
            '[{"error":"Insufficient margin to place order. asset=1"}]}}}'
        ),
        ccxt.InvalidOrder(
            'hyperliquid {"status":"ok","response":{"type":"order","data":{"statuses":'
            '[{"error":"Order has invalid size."}]}}}'
        ),
        ccxt.ExchangeError(
            'hyperliquid {"status":"ok","response":{"type":"order","data":{"statuses":'
            '[{"error":"Order has invalid price."}]}}}'
        ),
    ],
)
def test_certain_rejections_are_final(error: Exception) -> None:
    fake = FakeHyperliquid()
    fake.fail["order"] = error
    ack = _venue(fake).place(_order())

    assert (ack.accepted, ack.status) == (False, "VENUE_REJECTED")
    assert ack.reason.startswith(("Insufficient margin", "Order has invalid"))


def test_error_status_in_reply_is_rejection() -> None:
    fake = FakeHyperliquid()
    fake.reply = {"error": "Order could not immediately match against any resting orders."}
    ack = _venue(fake).place(_order())

    assert (ack.accepted, ack.status) == (False, "VENUE_REJECTED")


@pytest.mark.parametrize(
    "error",
    [
        ccxt.RequestTimeout("hyperliquid POST https://api.hyperliquid-testnet.xyz/exchange"),
        ccxt.ExchangeNotAvailable("hyperliquid 502 Bad Gateway"),
        ccxt.NetworkError("connection reset"),
        ccxt.ExchangeError('hyperliquid {"status":"err","response":"something unexpected"}'),
        ccxt.OrderNotFound("hyperliquid unknownOid"),
    ],
)
def test_network_and_unknown_errors_are_uncertain(error: Exception) -> None:
    fake = FakeHyperliquid()
    fake.fail["order"] = error

    with pytest.raises(VenueError) as info:
        _venue(fake).place(_order())
    assert info.value.transient
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def test_status_lookup_failure_does_not_send() -> None:
    fake = FakeHyperliquid()
    fake.fail["orderStatus"] = ccxt.RequestTimeout("timeout")

    with pytest.raises(VenueError):
        _venue(fake).place(_order())
    assert fake.actions == []


# --- query order dan cancel --------------------------------------------------------------


def test_get_order_parses_decimals_and_partial_fill() -> None:
    fake = FakeHyperliquid()
    venue = _venue(fake)
    venue.place(_order(kind="limit", limit="75000", qty="0.002"))
    entry = cast("Json", fake.orders[cloid_of(CID)]["order"])
    entry["sz"] = "0.0015"

    order = venue.get_order(CID)

    assert order is not None
    assert (order.symbol, order.side, order.type) == (BTC, "buy", "limit")
    assert (order.qty, order.filled_qty, order.limit_price) == (D("0.002"), D("0.0005"),
                                                                D("75000"))  # fmt: skip
    assert order.status == "PARTIALLY_FILLED"
    assert order.client_order_id == CID
    assert venue.get_order("taos-1a2b3c-0123456789ab-e9") is None


def test_open_orders_after_restart_recover_client_ids() -> None:
    fake = FakeHyperliquid()
    _venue(fake).place(_order(STOP_CID, side="sell", kind="stop_market", trigger="70000",
                              reduce_only=True, leverage=None))  # fmt: skip

    [order] = _venue(fake).open_orders()

    assert order.client_order_id == STOP_CID
    assert (order.type, order.trigger_price, order.reduce_only) == ("stop_market", D("70000"),
                                                                    True)  # fmt: skip


def test_cancel_by_cloid_and_already_gone() -> None:
    fake = FakeHyperliquid()
    venue = _venue(fake)
    venue.place(_order(kind="limit", limit="75000"))

    ack = venue.cancel(CID)
    again = _venue(fake).cancel(CID)

    cancel = fake.actions[-1]
    assert cancel == {"type": "cancelByCloid", "cancels": [{"asset": 1, "cloid": cloid_of(CID)}]}
    assert (ack.accepted, ack.status) == (True, "CANCELLED")
    assert (again.accepted, again.status) == (False, "CANCELLED")
    assert not venue.cancel("taos-1a2b3c-0123456789ab-e7").accepted


# --- akun: fill, event, posisi, saldo ----------------------------------------------------


def test_fills_are_decimal_with_stable_ids() -> None:
    fake = FakeHyperliquid()
    venue = _venue(fake)
    venue.place(_order(qty="0.001"))
    fake.add_fill(coin="ETH", px="1979.9", sz="0.1", side="A", oid=1, cloid=None)  # luar TAOS

    [fill] = venue.fetch_fills(EPOCH)
    [again] = _venue(fake).fetch_fills(EPOCH)  # restart: cid dipulihkan dari cloid

    assert fill == again
    assert fill.client_order_id == CID
    assert (fill.qty, fill.price, fill.fee, fill.fee_asset) == (D("0.001"), D("75602.5"),
                                                                D("0.034"), "USDC")  # fmt: skip
    assert fill.side == "buy"
    assert fill.venue_fill_id == "70001:9000"


def test_fill_paging_continues_past_full_page(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeHyperliquid()
    fake.page["userFillsByTime"] = 2
    monkeypatch.setattr(hyperliquid, "FILL_PAGE", 2)
    cloid = cloid_of(CID)
    for i in range(5):  # dua fill per milidetik: halaman penuh berakhir di waktu kembar
        fake.add_fill(coin="BTC", px="75602.5", sz="0.001", side="B", oid=9000, cloid=cloid,
                      time=NOW_MS - 10_000 + i // 2)  # fmt: skip

    fills = _venue(fake).fetch_fills(EPOCH)

    assert len(fills) == 5
    assert len({f.venue_fill_id for f in fills}) == 5


def test_funding_events_are_decimal_with_stable_ids() -> None:
    fake = FakeHyperliquid()
    fake.funding = [
        {"time": NOW_MS - 3_600_000, "hash": "0x" + "0" * 64,
         "delta": {"type": "funding", "coin": "BTC", "usdc": "-0.002141", "szi": "0.002",
                   "fundingRate": "0.0000125", "nSamples": None}},
    ]  # fmt: skip
    venue = _venue(fake)

    [event] = venue.fetch_perp_events(EPOCH)
    [again] = _venue(fake).fetch_perp_events(EPOCH)

    assert event == again
    assert (event.kind, event.symbol, event.qty, event.amount) == (
        "funding", BTC, D("0.002"), D("-0.002141"),
    )  # fmt: skip
    assert event.price == D("85640")  # |usdc| / (|szi| x rate): harga oracle pendekatan
    assert event.id.startswith("funding:BTC:")


LIQ: Json = {"liquidatedUser": ACCOUNT, "markPx": "50400.0", "method": "market"}


def _liquidation_fill(fake: FakeHyperliquid, sz: str, start: str, n: int, time: int) -> None:
    fake.add_fill(coin="BTC", px="50400.0", sz=sz, side="A", oid=1, cloid=None, start=start,
                  liquidation=LIQ, tx_hash="0x" + f"{n:02x}" * 32, time=time)  # fmt: skip


def test_full_liquidation_becomes_perp_event_not_fill() -> None:
    fake = FakeHyperliquid()
    _liquidation_fill(fake, "0.0015", "0.002", 0xEE, NOW_MS - 2000)
    _liquidation_fill(fake, "0.0005", "0.0005", 0xEE, NOW_MS - 2000)
    venue = _venue(fake)

    assert venue.fetch_fills(EPOCH) == ()
    [event] = venue.fetch_perp_events(EPOCH)

    assert (event.kind, event.qty, event.price) == ("liquidation", D("0.002"), D("50400"))
    assert event.id == f"liquidation:BTC:0x{'ee' * 32}"


def test_liquidation_slices_across_transactions_close_the_whole_position() -> None:
    fake = FakeHyperliquid()
    _liquidation_fill(fake, "0.0012", "0.002", 0xA1, NOW_MS - 5000)
    _liquidation_fill(fake, "0.0008", "0.0008", 0xA2, NOW_MS - 2000)

    [event] = _venue(fake).fetch_perp_events(EPOCH)

    assert event.qty == D("0.002")  # = qty journal sebelum likuidasi: posisi diratakan sekali
    assert event.id == f"liquidation:BTC:0x{'a2' * 32}"


def test_partial_liquidation_emits_no_event_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeHyperliquid()
    _liquidation_fill(fake, "0.0012", "0.002", 0xA1, NOW_MS - 5000)  # sisa 0.0008 masih terbuka
    venue = _venue(fake)

    with caplog.at_level("ERROR", logger="taos.venues"):
        events = venue.fetch_perp_events(EPOCH)
        fills = venue.fetch_fills(EPOCH)

    # Tanpa event: journal tidak diratakan dan stop proteksi tetap; rekonsiliasi menandai selisih.
    assert (events, fills) == ((), ())
    assert any("partial liquidation" in r.getMessage() and BTC in r.getMessage()
               for r in caplog.records)  # fmt: skip


def test_fill_without_taos_order_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeHyperliquid()
    fake.add_fill(coin="ETH", px="1979.9", sz="0.1", side="A", oid=1, cloid=None)  # mis. ADL
    venue = _venue(fake)

    with caplog.at_level("ERROR", logger="taos.venues"):
        assert venue.fetch_fills(EPOCH) == ()
        assert venue.fetch_fills(EPOCH) == ()

    messages = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert len(messages) == 1
    assert "ETH/USDC:USDC" in messages[0]
    assert "sell" in messages[0]
    assert "0.1" in messages[0]


def test_positions_from_clearinghouse_state() -> None:
    fake = FakeHyperliquid()
    fake.positions = [_position("BTC", "-0.002", value=3), _position("ETH", "0.0", value=3)]

    positions = _venue(fake).perp_positions()

    assert list(positions) == [BTC]
    pos = positions[BTC]
    assert (pos.qty, pos.avg_entry, pos.margin, pos.leverage) == (
        D("-0.002"), D("75602.7"), D("63.24"), D(3),
    )  # fmt: skip


def test_balances_free_is_withdrawable_locked_is_margin() -> None:
    fake = FakeHyperliquid()
    fake.margin_used = "22.680823"

    [(asset, balance)] = _venue(fake).balances().items()

    assert asset == "USDC"
    assert (balance.free, balance.locked) == (D("1000.5"), D("22.680823"))


def test_float_in_payload_is_refused() -> None:
    fake = FakeHyperliquid()
    fake.withdrawable = 1000.5  # type: ignore[assignment]

    with pytest.raises(VenueError, match="float"):
        _venue(fake).balances()


# --- dead-man switch ---------------------------------------------------------------------


def test_schedule_cancel_sets_and_clears() -> None:
    fake = FakeHyperliquid()
    venue = _venue(fake)

    venue.schedule_cancel(NOW + timedelta(minutes=3))
    venue.schedule_cancel(None)

    assert fake.actions == [
        {"type": "scheduleCancel", "time": NOW_MS + 180_000},
        {"type": "scheduleCancel"},
    ]


def test_schedule_cancel_rejects_too_close_or_naive_deadline() -> None:
    venue = _venue(FakeHyperliquid())

    with pytest.raises(ValueError, match="5 s"):
        venue.schedule_cancel(NOW + timedelta(seconds=2))
    with pytest.raises(ValueError, match="timezone"):
        venue.schedule_cancel(datetime(2030, 1, 1))


def test_schedule_cancel_venue_refusal_is_not_transient() -> None:
    fake = FakeHyperliquid()
    fake.fail["scheduleCancel"] = ccxt.ExchangeError(
        'hyperliquid {"status":"err","response":"Cannot set scheduled cancel time until enough '
        'volume traded. Required: $1000000. Traded: $373.47205."}'
    )

    with pytest.raises(VenueError) as info:
        _venue(fake).schedule_cancel(NOW + timedelta(minutes=3))
    assert not info.value.transient
    assert "enough volume" in str(info.value)


# --- rahasia -----------------------------------------------------------------------------


def test_private_key_never_appears_in_errors_or_repr() -> None:
    fake = FakeHyperliquid()
    leak = f"signing failed: privateKey={SECRET} url=https://api.hyperliquid-testnet.xyz/exchange"
    venue = _venue(fake)
    errors: list[str] = []
    for kind in ("order", "scheduleCancel"):
        fake.fail[kind] = ccxt.ExchangeError(leak)
        try:
            if kind == "order":
                venue.place(_order())
            else:
                venue.schedule_cancel(NOW + timedelta(minutes=3))
        except VenueError as exc:
            errors.append(str(exc))
    fake.fail["clearinghouseState"] = ccxt.AuthenticationError(leak)
    with pytest.raises(VenueError) as info:
        venue.balances()
    errors.append(str(info.value))

    assert len(errors) == 3
    for text in (*errors, repr(venue), str(vars(venue))):
        assert SECRET not in text
        assert SECRET[2:] not in text
