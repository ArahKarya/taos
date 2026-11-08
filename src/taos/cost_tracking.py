"""ModelClient pembungkus yang mencatat biaya setiap panggilan ke `llm_costs` (FR-EVAL-03).

Dipakai sesi yang memegang runtime trading: chat dengan toolset trading dan sesi strategi LLM.
`model_usage` di state.db tetap dicatat agent loop; salinan di trades.db ini yang dibaca R17 dan
`taos report`, beserta strategi dan sinyal pemilik biaya.
"""

import logging
from dataclasses import dataclass

from taos.llm.types import LlmResult, Message, ModelClient, ToolSpec
from taos.oms.costs import LlmCostLedger

_log = logging.getLogger("taos.costs")


@dataclass(frozen=True)
class CostRecordingModel:
    inner: ModelClient
    ledger: LlmCostLedger
    session_id: str
    strategy_id: str | None = None
    signal_id: str | None = None
    task: str = "agent"

    def complete(
        self,
        *,
        system: str,
        messages: tuple[Message, ...],
        tools: tuple[ToolSpec, ...] = (),
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LlmResult:
        result = self.inner.complete(
            system=system, messages=messages, tools=tools, model=model, max_tokens=max_tokens
        )
        usage = result.response.usage
        try:
            self.ledger.record(
                session_id=self.session_id,
                model=result.model,
                task=self.task,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=result.cost_usd,
                priced=result.priced,
                strategy_id=self.strategy_id,
                signal_id=self.signal_id,
            )
        except Exception:
            # Biaya sudah terjadi; respons tetap dipakai, kegagalan pencatatan harus terlihat.
            _log.exception("recording LLM cost for session %s failed", self.session_id)
        return result
