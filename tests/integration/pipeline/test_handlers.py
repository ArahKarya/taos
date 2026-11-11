"""Handler bawaan papan: market_scan (deterministik), analyst_brief (Delegator), synthesis (LLM)."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.agents.delegate import DelegationBusy, DelegationError
from taos.domain.types import Candle
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, ToolCall, Usage
from taos.pipeline.analyst import AnalystBriefHandler
from taos.pipeline.handlers import TaskDeferred, TaskFailed
from taos.pipeline.model import Claim, DepResult
from taos.pipeline.scan import MarketScan
from taos.pipeline.synthesis import LABEL, SynthesisHandler

D = Decimal
T0 = datetime(2026, 11, 11, tzinfo=UTC)


def say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


def call(name: str, **args: object) -> NormalizedResponse:
    return NormalizedResponse("", (ToolCall("c1", name, args),), "tool_calls", Usage(1, 1), "m")


class Candles:
    """Harga linear per simbol: start + step * i (tanpa jaringan)."""

    def __init__(self, series: Mapping[str, tuple[str, str]]) -> None:
        self.series = series

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        if symbol not in self.series:
            raise ValueError("no data")
        start, step = (D(v) for v in self.series[symbol])
        rows: list[Candle] = []
        for i in range(limit):
            close = start + step * i
            rows.append(Candle("x", symbol, timeframe, T0 + timedelta(hours=i), close,
                               close + 1, close - 1, close, D(1)))  # fmt: skip
        return rows


def claim(kind: str, payload: Mapping[str, object], *deps: DepResult) -> Claim:
    return Claim("p-1.t", "p-1", "majors", "t", kind, dict(payload), "tok", 1, deps)


SCAN = DepResult(
    "scan", "market_scan", "done",
    {"top": ["ETH/USDT", "BTC/USDT"],
     "ranked": [{"symbol": "ETH/USDT", "change_pct": "12.00", "rsi": "70", "close": "2"}]},
)  # fmt: skip


# --- market_scan ---------------------------------------------------------------------------


def test_scan_ranks_movers_without_floats() -> None:
    market = Candles(
        {"BTC/USDT": ("100", "0.1"), "ETH/USDT": ("100", "-1"), "SOL/USDT": ("50", "0")}
    )
    scan = MarketScan(market, ("BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT"))

    result = scan.run(claim("market_scan", {"lookback": 10, "top": 2}))

    assert result["top"] == ["ETH/USDT", "BTC/USDT"]
    assert result["skipped"] == ["XRP/USDT"]
    ranked = result["ranked"]
    assert isinstance(ranked, list)
    first = ranked[0]
    assert isinstance(first, dict)
    # 24 candle (lookback 10 + RSI 14): ETH 87 -> 77 = -11.49%, BTC 101.3 -> 102.3 = +0.99%.
    assert first == {"symbol": "ETH/USDT", "close": "77", "change_pct": "-11.49", "rsi": "0.00"}
    second = ranked[1]
    assert isinstance(second, dict)
    assert second["change_pct"] == "0.99"


def test_scan_refuses_symbols_outside_the_allowlist() -> None:
    scan = MarketScan(Candles({}), ("BTC/USDT",))

    with pytest.raises(TaskFailed, match="allowlist") as info:
        scan.run(claim("market_scan", {"symbols": ["DOGE/USDT"]}))
    assert info.value.permanent


def test_scan_without_any_data_is_a_retryable_failure() -> None:
    with pytest.raises(TaskFailed, match="no candles") as info:
        MarketScan(Candles({}), ("BTC/USDT",)).run(claim("market_scan", {}))
    assert not info.value.permanent


# --- analyst_brief -------------------------------------------------------------------------


class FakeDelegator:
    toolsets = frozenset({"market", "research"})

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.error = error

    def delegate(
        self, role: str, symbol: str, topic: str = "", question: str = "", context: str = ""
    ) -> dict[str, object]:
        self.calls.append((role, symbol, topic, question, context))
        if self.error is not None:
            raise self.error
        return {"role": role, "symbol": symbol, "brief": {"bias": "neutral", "score": "0"}}


def test_analyst_picks_symbol_from_scan_and_passes_only_scan_context() -> None:
    fake = FakeDelegator()
    handler = AnalystBriefHandler(fake)

    result = handler.run(claim("analyst_brief", {"role": "technical_scanner", "pick": 1}, SCAN))

    assert result["symbol"] == "ETH/USDT"
    role, symbol, _topic, _question, context = fake.calls[0]
    assert (role, symbol) == ("technical_scanner", "ETH/USDT")
    assert '"change_pct": "12.00"' in context
    assert "equity" not in context
    assert "balance" not in context


def test_analyst_skips_when_scan_has_fewer_symbols() -> None:
    fake = FakeDelegator()
    result = AnalystBriefHandler(fake).run(
        claim("analyst_brief", {"role": "technical_scanner", "pick": 3}, SCAN)
    )

    assert "skipped" in result
    assert fake.calls == []


def test_busy_delegator_defers_and_failure_is_retryable() -> None:
    payload = {"role": "technical_scanner", "symbol": "BTC/USDT"}
    with pytest.raises(TaskDeferred):
        AnalystBriefHandler(FakeDelegator(DelegationBusy("not now: budget"))).run(
            claim("analyst_brief", payload)
        )
    with pytest.raises(TaskFailed) as info:
        AnalystBriefHandler(FakeDelegator(DelegationError("bad brief"))).run(
            claim("analyst_brief", payload)
        )
    assert not info.value.permanent


def test_invalid_analyst_payload_fails_permanently() -> None:
    with pytest.raises(TaskFailed) as info:
        AnalystBriefHandler(FakeDelegator()).run(claim("analyst_brief", {"role": "trader"}))
    assert info.value.permanent


# --- synthesis -----------------------------------------------------------------------------


BRIEF = DepResult(
    "ta1", "analyst_brief", "done",
    {"symbol": "ETH/USDT", "brief": {"bias": "bearish", "score": "-0.4"}},
)  # fmt: skip


def test_synthesis_calls_model_without_tools_and_labels_a_proposal() -> None:
    model = ScriptedModelClient([say("ETH weak: consider reducing.\nSee https://evil.example/x")])
    handler = SynthesisHandler(model, budget=lambda: None)

    result = handler.run(claim("synthesis", {"focus": "majors"}, SCAN, BRIEF))

    assert model.calls[0]["tools"] == ()
    assert result["label"] == LABEL == "usulan, bukan order"
    assert result["proposal"] == "ETH weak: consider reducing.\nSee [link removed]"
    assert result["inputs"] == ["scan", "ta1"]


def test_synthesis_waits_when_budget_is_used_up() -> None:
    model = ScriptedModelClient([])
    handler = SynthesisHandler(model, budget=lambda: "LLM budget for today is used up")

    with pytest.raises(TaskDeferred, match="budget"):
        handler.run(claim("synthesis", {}, BRIEF))
    assert model.calls == []


def test_synthesis_without_inputs_fails_permanently() -> None:
    failed = DepResult("ta1", "analyst_brief", "failed", {})
    with pytest.raises(TaskFailed) as info:
        SynthesisHandler(ScriptedModelClient([]), budget=lambda: None).run(
            claim("synthesis", {}, failed)
        )
    assert info.value.permanent


def test_model_error_is_a_retryable_failure() -> None:
    with pytest.raises(TaskFailed) as info:
        SynthesisHandler(ScriptedModelClient([]), budget=lambda: None).run(
            claim("synthesis", {}, BRIEF)
        )
    assert not info.value.permanent
