"""Setiap tool trading diuji lewat Dispatcher (validasi skema, amplop, dan jalur Risk -> OMS)."""

import json
from decimal import Decimal
from typing import Any

import pytest

from taos.tools.builtin.trading import TRADING_TOOLSETS
from tests.integration.oms.stack import SYMBOL
from tests.integration.tools.conftest import Harness, make_candles

D = Decimal


# --- market ------------------------------------------------------------------------------


def test_get_price(harness: Harness) -> None:
    data = harness.data("get_price", symbol=SYMBOL)

    assert (data["bid"], data["ask"], data["mid"], data["spread"]) == (
        "99.99",
        "100.01",
        "100",
        "0.02",
    )
    assert data["age_s"] == 0


def test_market_tools_reject_unknown_symbol(harness: Harness) -> None:
    assert "unknown symbol" in harness.error("get_price", symbol="DOGE/USDT")


def test_get_order_book(harness: Harness) -> None:
    data = harness.data("get_order_book", symbol=SYMBOL, depth=3)

    assert data["bids"] == [["99.99", "100"]]
    assert data["asks"] == [["100.01", "100"]]


def test_get_candles_and_indicators(harness: Harness) -> None:
    harness.reader.candles_by_tf["1h"] = make_candles(harness.stack)

    candles = harness.data("get_candles", symbol=SYMBOL, timeframe="1h", limit=5)
    assert len(candles["rows"]) == 5
    assert candles["rows"][-1][4] == "102.9"

    for name in ("sma", "ema", "rsi", "atr", "bollinger", "vwap"):
        data = harness.data("get_indicator", symbol=SYMBOL, timeframe="1h", name=name, period=5)
        assert data["indicator"] == name
    sma = harness.data("get_indicator", symbol=SYMBOL, timeframe="1h", name="sma", period=5)
    assert sma["last"] == "102.7"


def test_candle_limit_is_capped_by_schema(harness: Harness) -> None:
    assert "maximum" in harness.error("get_candles", symbol=SYMBOL, timeframe="1h", limit=500)


# --- trade + account ---------------------------------------------------------------------


def _open(harness: Harness, qty: str = "0.1", stop: str = "97") -> dict[str, Any]:
    return harness.data("propose_order", symbol=SYMBOL, side="buy", type="market", qty=qty,
                        stop_loss=stop, rationale="ema cross")  # fmt: skip


def test_propose_order_opens_position_with_stop(harness: Harness) -> None:
    result = _open(harness)

    assert result["approved"] is True
    assert result["status"] == "FILLED"
    assert result["order"] == {"filled_qty": "0.1", "avg_price": "100.01", "role": "entry"}
    positions = harness.data("get_positions")
    assert positions[0]["symbol"] == SYMBOL
    # Fee beli dipotong dalam BTC, jadi posisi bersih 0.0999.
    assert (positions[0]["qty"], positions[0]["stop"], positions[0]["stop_mode"]) == (
        "0.0999",
        "97",
        "native",
    )
    orders = harness.data("get_open_orders")
    assert [o["role"] for o in orders] == ["protective_stop"]
    balances = harness.data("get_balances")
    assert D(balances["BTC"]["free"]) + D(balances["BTC"]["locked"]) == D("0.0999")


def test_rejection_explains_failed_check(harness: Harness) -> None:
    result = harness.data("propose_order", symbol=SYMBOL, side="buy", type="market", qty="0.1")

    assert result["approved"] is False
    assert result["category"] == "policy"
    assert result["failed_check"]
    assert result["reason"].startswith(result["failed_check"])
    assert any(c["check"] == result["failed_check"] for c in result["failed_checks"])


def test_qty_is_floored_to_lot(harness: Harness) -> None:
    result = _open(harness, qty="0.123456789")

    assert result["order"]["filled_qty"] == "0.12345"


def test_float_numbers_are_rejected_by_schema(harness: Harness) -> None:
    content = harness.error("propose_order", symbol=SYMBOL, side="buy", type="market", qty=0.1)

    assert "invalid" in content.lower() or "string" in content


@pytest.mark.parametrize("field", ["origin", "max_order_pct", "venue", "config", "allowlist"])
def test_model_cannot_supply_origin_limits_or_config(harness: Harness, field: str) -> None:
    content = harness.error("propose_order", symbol=SYMBOL, side="buy", type="market", qty="0.1",
                            stop_loss="97", **{field: "operator"})  # fmt: skip

    assert "additional" in content.lower() or field in content
    assert harness.stack.journal.positions() == []


def test_no_tool_schema_accepts_privileged_fields(harness: Harness) -> None:
    # `leverage` per order sah sejak F6 (spec F6-5): hanya usulan, dibatasi R11 Risk Engine.
    forbidden = {"origin", "venue", "config", "allowlist", "kill", "max_leverage"}
    for spec in harness.registry.view(TRADING_TOOLSETS).specs():
        properties = set(spec.parameters.get("properties", {}))  # type: ignore[union-attr]
        assert not properties & forbidden, spec.name
        assert not any(p.startswith(("max_", "risk")) for p in properties), spec.name


def test_intent_origin_is_forced_to_agent(harness: Harness) -> None:
    _open(harness)

    rows = harness.stack.conn.execute(
        "SELECT i.origin FROM order_intents i JOIN orders o ON o.intent_id = i.id"
        " WHERE o.role = 'entry'"
    ).fetchall()
    assert [r[0] for r in rows] == ["agent"]


def test_close_position_full_and_partial(harness: Harness) -> None:
    _open(harness)

    part = harness.data("close_position", symbol=SYMBOL, fraction="0.3")
    assert part["approved"] is True
    position = harness.data("get_positions")[0]
    assert position["qty"] == "0.06993"  # sisa tetap di atas min_notional (bukan dust)
    assert position["stop"] == "97"  # sisa posisi dilindungi stop baru seukuran sisanya
    stops = harness.data("get_open_orders")
    assert [(o["role"], o["qty"]) for o in stops] == [("protective_stop", "0.06993")]

    rest = harness.data("close_position", symbol=SYMBOL)
    assert rest["approved"] is True
    assert harness.data("get_positions") == []
    assert harness.data("get_open_orders") == []


def test_close_position_without_position(harness: Harness) -> None:
    assert "no open position" in harness.error("close_position", symbol=SYMBOL, fraction="0.5")
    assert "nothing to close" in harness.error("close_position", symbol=SYMBOL)


def test_close_fraction_above_one_rejected(harness: Harness) -> None:
    _open(harness)

    assert "between 0 and 1" in harness.error("close_position", symbol=SYMBOL, fraction="2")


def test_move_stop_only_tightens(harness: Harness) -> None:
    _open(harness)

    tighter = harness.data("move_stop", symbol=SYMBOL, new_stop="98")
    looser = harness.data("move_stop", symbol=SYMBOL, new_stop="96")

    assert tighter["moved"] is True
    assert looser["moved"] is False
    assert "loosen" in looser["reason"]
    assert harness.data("get_positions")[0]["stop"] == "98"


def test_cancel_order(harness: Harness) -> None:
    result = harness.data("propose_order", symbol=SYMBOL, side="buy", type="limit", qty="0.1",
                          limit_price="95", stop_loss="93")  # fmt: skip
    assert result["approved"] is True, result
    cid = result["client_order_id"]

    cancelled = harness.data("cancel_order", client_order_id=cid)

    assert cancelled["cancelled"] is True
    assert harness.data("get_open_orders") == []


def test_protective_stop_cannot_be_cancelled(harness: Harness) -> None:
    _open(harness)
    stop_cid = harness.data("get_open_orders")[0]["client_order_id"]

    assert "protective stops cannot be cancelled" in harness.error(
        "cancel_order", client_order_id=stop_cid
    )


def test_cancel_unknown_order(harness: Harness) -> None:
    assert "unknown order" in harness.error("cancel_order", client_order_id="nope")


# --- journal -----------------------------------------------------------------------------


def test_search_and_get_trade_chain(harness: Harness) -> None:
    result = _open(harness)

    hits = harness.data("search_trades", query="ema cross")
    assert hits
    assert hits[0]["source"] == "order_intents"
    chain = harness.data("get_trade", id=result["client_order_id"])

    assert chain["intent"]["rationale"] == "ema cross"
    assert chain["intent"]["origin"] == "agent"
    assert [d["decision"] for d in chain["decisions"]] == ["approved"]
    assert [o["role"] for o in chain["orders"]] == ["entry"]
    assert len(chain["fills"]) >= 1
    assert harness.data("get_trade", id=hits[0]["id"])["intent_id"] == chain["intent_id"]


def test_journal_results_are_marked_untrusted(harness: Harness) -> None:
    _open(harness)

    envelope = json.loads(harness.call("search_trades", query="ema").content)

    assert envelope.get("untrusted") is True or "untrusted" in json.dumps(envelope)


@pytest.mark.parametrize("query", ['"', "AND OR NOT", "x) OR (y", "NEAR(a b"])
def test_search_query_syntax_cannot_break_fts(harness: Harness, query: str) -> None:
    result = harness.call("search_trades", query=query)

    assert result.ok or "at least one word" in result.content


def test_get_trade_unknown(harness: Harness) -> None:
    assert "no trade found" in harness.error("get_trade", id="missing")


def test_partial_close_leaving_dust_closes_position(harness: Harness) -> None:
    _open(harness)

    harness.data("close_position", symbol=SYMBOL, fraction="0.5")

    # Sisa ~4.99 USDT < min_notional 5: dust, bukan posisi (FR-OMS-04); tidak ada stop tergantung.
    assert harness.data("get_positions") == []
    assert harness.data("get_open_orders") == []


def test_ids_survive_result_redaction(harness: Harness) -> None:
    _open(harness)

    hit = harness.data("search_trades", query="ema")[0]

    assert "***" not in json.dumps(hit)
    assert harness.data("get_trade", id=hit["id"])["intent_id"] == hit["id"]


# --- tepi: data belum ada dan validasi angka ----------------------------------------------


def test_missing_price_and_book_are_reported(harness: Harness) -> None:
    harness.stack.market.quotes.clear()
    harness.stack.market.books.clear()

    assert "no price" in harness.error("get_price", symbol=SYMBOL)
    assert "no order book" in harness.error("get_order_book", symbol=SYMBOL)


def test_move_stop_without_quote_is_refused(harness: Harness) -> None:
    _open(harness)
    harness.stack.market.quotes.clear()

    result = harness.data("move_stop", symbol=SYMBOL, new_stop="98")

    assert result["moved"] is False
    assert harness.data("get_positions")[0]["stop"] == "97"


@pytest.mark.parametrize("qty", ["0", "0.000001"])
def test_zero_or_sub_lot_qty_is_refused(harness: Harness, qty: str) -> None:
    content = harness.error("propose_order", symbol=SYMBOL, side="buy", type="market", qty=qty,
                            stop_loss="97")  # fmt: skip

    assert "> 0" in content or "rounds to zero" in content


def test_to_decimal_rejects_garbage() -> None:
    from taos.tools.builtin.trading_context import to_decimal  # noqa: PLC0415

    with pytest.raises(ValueError, match="decimal string"):
        to_decimal("abc", "qty")
    with pytest.raises(ValueError, match="> 0"):
        to_decimal("NaN", "qty")
