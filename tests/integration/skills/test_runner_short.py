"""F6-5 (#107): strategi short di perps (B36) — buka, tutup, batas sisi, leverage."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.skills.runner import Candidate, Review, _apply_review  # pyright: ignore[reportPrivateUsage]
from tests.integration.oms.stack import SYMBOL, Stack, make_stack
from tests.integration.skills.test_runner import CROSS_DOWN, ScriptedMarket, _run, _runner, example

D = Decimal
COVER = [*CROSS_DOWN, D(110)]  # EMA cepat kembali di atas EMA lambat: kondisi bullish


@pytest.fixture
def perp(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path, perp=True)
    yield built
    built.conn.close()


def _one(stack: Stack, closes: list[Decimal], **spec: Any) -> tuple[Any, Any, Any]:
    strategy = example(**spec)
    market = ScriptedMarket(stack, list(closes))
    runner = _runner(stack, strategy, market)
    [step] = _run(runner, strategy)
    return step, runner, market


def test_bearish_signal_opens_a_short_with_a_stop_above(perp: Stack) -> None:
    step, _r, _m = _one(perp, CROSS_DOWN, sides="both")

    assert step.status == "submitted", step
    position = perp.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty < 0
    assert position.stop_price is not None
    assert position.stop_price > D("99.99")
    (direction,) = perp.conn.execute("SELECT direction FROM signals").fetchone()
    assert direction == "short"


def test_bullish_condition_covers_the_short(perp: Stack) -> None:
    strategy = example(sides="short")
    market = ScriptedMarket(perp, list(CROSS_DOWN))
    runner = _runner(perp, strategy, market)
    _run(runner, strategy)

    market.closes = list(COVER)
    [cover] = _run(runner, strategy)

    assert cover.status == "submitted", cover  # type: ignore[attr-defined]
    assert perp.journal.position("paper", SYMBOL).qty == 0  # type: ignore[union-attr]
    directions = [r[0] for r in perp.conn.execute("SELECT direction FROM signals ORDER BY rowid")]
    assert directions == ["short", "flat"]


def test_long_only_strategy_never_shorts_on_perps(perp: Stack) -> None:
    step, _r, _m = _one(perp, CROSS_DOWN)

    assert step.status == "ignored"
    assert perp.journal.position("paper", SYMBOL) is None


def test_spot_never_shorts_even_if_the_strategy_allows_it(tmp_path: Path) -> None:
    spot = make_stack(tmp_path)
    try:
        step, _r, _m = _one(spot, CROSS_DOWN, sides="both")

        assert step.status == "ignored"
        assert "sides=['long']" in step.detail
    finally:
        spot.conn.close()


def test_strategy_leverage_reaches_the_order(perp: Stack) -> None:
    step, _r, _m = _one(perp, CROSS_DOWN, sides="both", leverage=D(2))

    assert step.status == "submitted", step
    assert perp.journal.position("paper", SYMBOL).leverage == D(2)  # type: ignore[union-attr]


def test_watch_blocks_new_shorts(perp: Stack) -> None:
    step, _r, _m = _one(perp, CROSS_DOWN, sides="both", status="watch")

    assert (step.status, step.detail) == ("ignored", "watch: exits only")


def test_review_can_only_tighten_a_short_stop_downwards() -> None:
    short = Candidate("s", SYMBOL, "sig", D(100), D(105), D(1), "r", side="short")

    tighter = _apply_review(short, Review("approve", tighter_stop=D(103)), D("0.001"))
    looser = _apply_review(short, Review("approve", tighter_stop=D(108)), D("0.001"))

    assert isinstance(tighter, Candidate)
    assert tighter.stop == D(103)
    assert isinstance(looser, Candidate)
    assert looser.stop == D(105)


def test_agent_leverage_is_only_a_proposal(perp: Stack) -> None:
    from taos.tools.builtin.trade import register_trade_tools  # noqa: PLC0415
    from taos.tools.builtin.trading_context import TradingContext  # noqa: PLC0415
    from taos.tools.registry import ToolRegistry  # noqa: PLC0415

    registry = ToolRegistry()
    ctx = TradingContext(oms=perp.oms, market=perp.market, venue="paper", symbols=(SYMBOL,))  # type: ignore[arg-type]
    register_trade_tools(registry, ctx)
    entry = registry.get("propose_order")
    assert entry is not None

    too_much = entry.handler(symbol=SYMBOL, side="sell", type="market", qty="0.1",
                             stop_loss="103", leverage="10")  # fmt: skip
    fine = entry.handler(symbol=SYMBOL, side="sell", type="market", qty="0.1",
                         stop_loss="103", leverage="2")  # fmt: skip

    assert not too_much["approved"]  # type: ignore[index]
    assert "R11" in too_much["reason"]  # type: ignore[index]
    assert fine["approved"], fine  # type: ignore[index]
    assert perp.journal.position("paper", SYMBOL).leverage == D(2)  # type: ignore[union-attr]
