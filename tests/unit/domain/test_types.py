from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.domain.types import (
    Balance,
    Candle,
    MarketRules,
    OrderBook,
    OrderIntent,
    Position,
    PriceQuote,
)

T0 = datetime(2026, 11, 4, 1, 0, tzinfo=UTC)
D = Decimal


def _intent(**overrides: object) -> OrderIntent:
    values: dict[str, object] = {
        "venue": "paper",
        "symbol": "BTC/USDT",
        "side": "buy",
        "type": "market",
        "qty": D("0.001"),
    }
    values.update(overrides)
    return OrderIntent(**values)  # type: ignore[arg-type]


def test_intent_defaults() -> None:
    intent = _intent()

    assert intent.origin == "agent"
    assert intent.reduce_only is False
    assert len(intent.intent_id) == 32
    assert intent.created_at.tzinfo is not None


def test_intent_ids_are_unique() -> None:
    assert _intent().intent_id != _intent().intent_id


@pytest.mark.parametrize("field", ["qty", "limit_price", "trigger_price", "attached_stop_loss"])
def test_intent_rejects_float(field: str) -> None:
    values: dict[str, object] = {"type": "stop_limit", "limit_price": D(1), "trigger_price": D(1)}
    values[field] = 0.5

    with pytest.raises(TypeError, match="Decimal"):
        _intent(**values)


@pytest.mark.parametrize("qty", [D(0), D(-1), D("NaN"), D("Infinity")])
def test_intent_qty_must_be_positive_and_finite(qty: Decimal) -> None:
    with pytest.raises(ValueError, match="qty"):
        _intent(qty=qty)


@pytest.mark.parametrize(
    ("order_type", "missing"),
    [
        ("limit", "limit_price"),
        ("stop_limit", "limit_price"),
        ("stop_market", "trigger_price"),
        ("take_profit_market", "trigger_price"),
    ],
)
def test_intent_requires_prices_for_type(order_type: str, missing: str) -> None:
    values: dict[str, object] = {"type": order_type, "limit_price": D(100), "trigger_price": D(99)}
    values[missing] = None

    with pytest.raises(ValueError, match=missing):
        _intent(**values)


def test_intent_rejects_non_positive_prices() -> None:
    with pytest.raises(ValueError, match="attached_stop_loss"):
        _intent(attached_stop_loss=D(0))


@pytest.mark.parametrize(
    ("field", "value"), [("side", "hold"), ("type", "iceberg"), ("origin", "llm")]
)
def test_intent_rejects_unknown_enums(field: str, value: str) -> None:
    with pytest.raises(ValueError, match=field):
        _intent(**{field: value})


def test_intent_is_frozen() -> None:
    with pytest.raises(AttributeError):
        _intent().qty = D(1)  # type: ignore[misc]


def test_quote_mid_and_age() -> None:
    quote = PriceQuote("paper", "BTC/USDT", D(100), D(102), D(101), T0, T0)

    assert quote.mid == D(101)
    assert quote.spread == D(2)
    assert quote.age(T0 + timedelta(seconds=7)) == timedelta(seconds=7)


def test_quote_rejects_crossed_book() -> None:
    with pytest.raises(ValueError, match="bid"):
        PriceQuote("paper", "BTC/USDT", D(103), D(102), D(101), T0, T0)


def test_order_book_depth_within_band() -> None:
    book = OrderBook(
        "paper",
        "BTC/USDT",
        bids=((D(100), D(1)), (D(99.5), D(2)), (D(98), D(5))),
        asks=((D(101), D(1)), (D("101.5"), D(3)), (D(103), D(4))),
        source_ts=T0,
        received_ts=T0,
    )

    # mid 100.5, ±1% = [99.495, 101.505]
    assert book.depth_within(D(1), "buy") == D(4)  # ask 101 + 101.5
    assert book.depth_within(D(1), "sell") == D(3)  # bid 100 + 99.5
    assert book.best_bid == D(100)
    assert book.best_ask == D(101)


def test_order_book_must_be_sorted() -> None:
    with pytest.raises(ValueError, match="sorted"):
        OrderBook("paper", "X/Y", bids=((D(1), D(1)), (D(2), D(1))), asks=(), source_ts=T0,
                  received_ts=T0)  # fmt: skip


def test_balance_total() -> None:
    assert Balance("USDT", D(10), D("2.5")).total == D("12.5")


def test_balance_rejects_negative() -> None:
    with pytest.raises(ValueError, match="negative"):
        Balance("USDT", D(-1), D(0))


def test_position_notional_and_side() -> None:
    long = Position("paper", "BTC/USDT", qty=D("0.5"), avg_entry=D(100))
    short = Position("paper", "BTC/USDT", qty=D("-0.5"), avg_entry=D(100))

    assert long.side == "long"
    assert short.side == "short"
    assert long.notional(D(110)) == D(55)
    assert short.notional(D(110)) == D(55)
    assert long.unrealized_pnl(D(110)) == D(5)
    assert short.unrealized_pnl(D(110)) == D(-5)


def test_market_rules_validation() -> None:
    with pytest.raises(ValueError, match="tick_size"):
        MarketRules("BTC/USDT", "BTC", "USDT", tick_size=D(0), lot_size=D("0.00001"),
                    min_qty=D("0.00001"), min_notional=D(5))  # fmt: skip


def test_candle_ohlc_consistency() -> None:
    with pytest.raises(ValueError, match="high"):
        Candle("paper", "BTC/USDT", "4h", T0, D(10), D(9), D(8), D(10), D(1))
