"""Monitor Live: pembungkus biaya memberi label tugas pada span `llm` di klien."""

from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from taos.cost_tracking import CostRecordingModel
from taos.llm.types import LlmResult, Message, NormalizedResponse, ToolSpec, Usage
from taos.obs import activity
from taos.oms.costs import LlmCostLedger


@dataclass
class _Seen:
    tasks: list[str]

    def complete(
        self,
        *,
        system: str,
        messages: tuple[Message, ...],
        tools: tuple[ToolSpec, ...] = (),
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LlmResult:
        del system, messages, tools, model, max_tokens
        self.tasks.append(activity.current_task())
        response = NormalizedResponse("ok", (), "stop", Usage(1, 1), "m")
        return LlmResult(response, "p", "m", Decimal(0), priced=True)


class _Ledger:
    def record(self, **_kw: object) -> None:
        return None


def _model(inner: _Seen, **kw: str | None) -> CostRecordingModel:
    return CostRecordingModel(inner, cast("LlmCostLedger", _Ledger()), "s1", **kw)  # type: ignore[arg-type]


def test_task_label_reaches_the_client_and_is_reset() -> None:
    seen = _Seen([])
    msg = (Message("user", "hi"),)

    _model(seen, task="autopilot").complete(system="S", messages=msg)
    _model(seen).complete(system="S", messages=msg)
    _model(seen, strategy_id="st-1").complete(system="S", messages=msg)

    assert seen.tasks == ["autopilot", "agent", "strategy"]
    assert activity.current_task() == "agent"
