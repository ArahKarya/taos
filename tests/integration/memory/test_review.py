"""F5-2 (#89): review latar belakang tiap N giliran (FR-MEM-04, B29)."""

import time
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from taos.config.profile import init_profile
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import LlmResult, NormalizedResponse, ToolCall, Usage
from taos.memory.review import BackgroundReviewer
from taos.memory.store import AGENT_NOTES, MemoryStore
from taos.oms.costs import LlmCostLedger
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.tools.builtin.trading_context import TradingContext
from tests.integration.skills.test_curator import _trades  # pyright: ignore[reportPrivateUsage]
from tests.integration.test_operator import FakeSource

NOW = datetime(2026, 12, 15, 1, 30, tzinfo=UTC)


def say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


def call(name: str, **args: object) -> NormalizedResponse:
    return NormalizedResponse("", (ToolCall("c1", name, args),), "tool_calls", Usage(1, 1), "m")


class Recording(ScriptedModelClient):
    def __init__(self, responses: tuple[NormalizedResponse, ...]) -> None:
        super().__init__(responses)
        self.models: list[str | None] = []

    def complete(self, **kwargs: Any) -> LlmResult:  # type: ignore[override]
        self.models.append(kwargs.get("model"))
        return super().complete(**kwargs)


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        "memory:\n  review_every: 2\n",
        encoding="utf-8",
    )
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


def _reviewer(
    rt: TradingRuntime, model: ScriptedModelClient, notes: list[str] | None = None
) -> BackgroundReviewer:
    trading = TradingContext(oms=rt.oms, market=rt.market, venue="paper", symbols=("BTC/USDT",))
    return BackgroundReviewer(
        paths=rt.paths, config=rt.config, trading=trading, model=model,
        notify=notes.append if notes is not None else None, clock=lambda: NOW,
    )  # fmt: skip


def _reviews(rt: TradingRuntime) -> list[tuple[str, int]]:
    with closing(db.open_database(rt.paths.state_db, "state")) as conn:
        return [(str(s), int(t)) for s, t in conn.execute(
            "SELECT status, trades FROM memory_reviews ORDER BY id")]  # fmt: skip


def test_review_saves_lessons_with_the_aux_model(runtime: TradingRuntime) -> None:
    _trades(runtime.paths, ["-2", "1", "-3"], start=NOW - timedelta(days=3))
    model = Recording((
        call("memory_add", text="BTC breakouts in Dec failed twice; wait for retest"),
        say("Saved one lesson about failed breakouts."),
    ))  # fmt: skip
    notes: list[str] = []

    detail = _reviewer(runtime, model, notes).review_now()

    store = MemoryStore.open(runtime.paths.state_db)
    try:
        assert store.entries(AGENT_NOTES) == ["BTC breakouts in Dec failed twice; wait for retest"]
    finally:
        store.close()
    assert detail == "Saved one lesson about failed breakouts."
    assert set(model.models) == {runtime.config.llm.aux["summarize"]}
    assert _reviews(runtime) == [("done", 3)]
    assert notes == ["🧠 Background review of 3 trade(s): Saved one lesson about failed breakouts."]
    tasks = {row[0] for row in runtime.oms.journal.connection.execute(
        "SELECT task FROM llm_costs")}  # fmt: skip
    assert tasks == {"review"}


def test_no_new_trades_means_no_llm_call(runtime: TradingRuntime) -> None:
    model = Recording(())

    assert _reviewer(runtime, model).review_now() == "nothing to review"
    assert model.models == []
    assert _reviews(runtime) == [("skipped", 0)]


def test_review_cannot_trade(runtime: TradingRuntime) -> None:
    _trades(runtime.paths, ["1"], start=NOW - timedelta(days=1))
    order = call("propose_order", symbol="BTC/USDT", side="buy", type="market", qty="0.1")

    _reviewer(runtime, Recording((order, say("done")))).review_now()

    intents = runtime.oms.journal.connection.execute(
        "SELECT COUNT(*) FROM order_intents WHERE origin = 'agent' AND session_id != 's'"
    ).fetchone()[0]
    assert intents == 0


def test_spent_budget_skips_the_review(runtime: TradingRuntime) -> None:
    from decimal import Decimal  # noqa: PLC0415

    _trades(runtime.paths, ["1"], start=NOW - timedelta(days=1))
    LlmCostLedger.for_oms(runtime.oms).record(
        session_id="s", model="m", task="agent", input_tokens=1, output_tokens=1,
        cost_usd=Decimal(25), priced=True,
    )  # fmt: skip
    model = Recording(())

    reason = _reviewer(runtime, model).review_now()

    assert "LLM budget" in reason
    assert model.models == []


def test_next_review_only_sees_newer_trades(runtime: TradingRuntime) -> None:
    _trades(runtime.paths, ["1", "2"], start=NOW - timedelta(days=3))
    reviewer = _reviewer(runtime, Recording((say("first"),)))
    reviewer.review_now()

    assert reviewer.review_now() == "nothing to review"


def test_every_nth_turn_starts_one_review_in_the_background(runtime: TradingRuntime) -> None:
    _trades(runtime.paths, ["1"], start=NOW - timedelta(days=1))
    reviewer = _reviewer(runtime, Recording((say("ok"),)))

    started = [reviewer.on_turn() for _ in range(3)]

    assert started == [False, True, False]
    deadline = time.monotonic() + 5
    while not _reviews(runtime) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _reviews(runtime) == [("done", 1)]


def test_review_every_zero_disables_it(runtime: TradingRuntime) -> None:
    trading = TradingContext(oms=runtime.oms, market=runtime.market, venue="paper",
                             symbols=("BTC/USDT",))  # fmt: skip
    off = TaosConfig.model_validate({**runtime.config.model_dump(mode="json"),
                                     "memory": {"review_every": 0}})  # fmt: skip
    reviewer = BackgroundReviewer(paths=runtime.paths, config=off, trading=trading,
                                  model=Recording(()))  # fmt: skip

    assert not any(reviewer.on_turn() for _ in range(25))
