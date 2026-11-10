"""Fase-fase satu giliran agent (FR-CORE-01..06, pola P2).

Tiap fase menerima `LoopState` (frozen) dan `TurnDeps`, lalu mengembalikan verdict bertipe:
`Continue` (lanjut ke fase berikut), `Break` (giliran berhenti dengan status tertentu), atau
`Return` (giliran selesai normal). Semua penulisan ke `state.db` lewat `SessionStore`.
"""

import logging
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from taos.core.budget import IterationBudget
from taos.core.interrupt import InterruptFlag
from taos.core.session_store import SessionStore
from taos.core.stop_gate import MAX_NUDGES, NUDGE_PREFIX, StopChecker, TurnView, evaluate
from taos.llm.types import LlmResult, Message, ModelClient, ToolCall, ToolSpec, Usage
from taos.prompt.builder import verify_prompt
from taos.tools.dispatch import Dispatcher, ToolResult

_log = logging.getLogger("taos.core")

PhaseName = Literal["build_context", "call_model", "run_tools", "stop_gate", "grace", "finalize"]
TurnStatus = Literal["completed", "interrupted", "budget_exhausted", "error"]
GRACE_MESSAGE = (
    NUDGE_PREFIX + "The iteration budget for this turn is exhausted. Do not call tools. Summarise "
    "what you did, what is unfinished, and what the operator should check."
)


@dataclass(frozen=True)
class LoopState:
    history: tuple[Message, ...]
    turn_start: int
    iterations: int = 0
    nudges: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: Decimal = Decimal(0)
    tool_results: tuple[ToolResult, ...] = ()
    pending_calls: tuple[ToolCall, ...] = ()
    final_text: str = ""


@dataclass(frozen=True)
class TurnResult:
    status: TurnStatus
    text: str
    iterations: int
    nudges: int
    usage: Usage
    cost_usd: Decimal
    tool_results: tuple[ToolResult, ...]
    error: str | None = None


@dataclass(frozen=True)
class Continue:
    state: LoopState
    next: PhaseName


@dataclass(frozen=True)
class Break:
    state: LoopState
    status: TurnStatus
    error: str | None = None


@dataclass(frozen=True)
class Return:
    result: TurnResult


Verdict = Continue | Break | Return


@dataclass(frozen=True)
class TurnDeps:
    session_id: str
    prompt_text: str
    prompt_sha256: str
    store: SessionStore
    model: ModelClient
    dispatcher: Dispatcher
    tools: tuple[ToolSpec, ...]
    max_output_tokens: int
    poll_interval_s: float
    checkers: Sequence[StopChecker]
    interrupt: InterruptFlag
    budget: IterationBudget
    # FR-CORE-08 tahap 1: pangkas hasil tool lama sebelum tiap panggilan model (deterministik,
    # hanya di memori). Menjaga giliran dengan loop tool panjang tetap muat di jendela.
    trim: Callable[[tuple[Message, ...]], tuple[Message, ...]] | None = None


def make_result(state: LoopState, status: TurnStatus, error: str | None = None) -> TurnResult:
    return TurnResult(
        status=status,
        text=state.final_text,
        iterations=state.iterations,
        nudges=state.nudges,
        usage=state.usage,
        cost_usd=state.cost_usd,
        tool_results=state.tool_results,
        error=error,
    )


# --- fase ----------------------------------------------------------------------------------


def build_context(state: LoopState, deps: TurnDeps) -> Verdict:
    # Prompt yang berubah di tengah sesi adalah bug; jangan kirim apa pun ke model.
    verify_prompt(deps.prompt_text, deps.prompt_sha256)
    if deps.interrupt.is_set():
        return Break(state, "interrupted", deps.interrupt.reason)
    if not deps.budget.try_consume():
        return Continue(state, "grace")
    history = deps.trim(state.history) if deps.trim is not None else state.history
    return Continue(replace(state, history=history, iterations=state.iterations + 1), "call_model")


def call_model(state: LoopState, deps: TurnDeps) -> Verdict:
    outcome = _ask_model(deps, state.history, deps.tools)
    if isinstance(outcome, Break):
        return replace(outcome, state=state)
    state = _account(state, deps, outcome, task="agent")
    response = outcome.response
    unique = _drop_duplicates(response.tool_calls)
    if unique:
        message = Message(role="assistant", content=response.content, tool_calls=unique)
        # Persist-before-execute (FR-CORE-02): niat tersimpan sebelum handler pertama dipanggil.
        deps.store.record_tool_intents(deps.session_id, message)
        history = (*state.history, message)
        return Continue(replace(state, history=history, pending_calls=unique), "run_tools")
    message = Message(role="assistant", content=response.content)
    deps.store.append_message(deps.session_id, message)
    history = (*state.history, message)
    return Continue(replace(state, history=history, final_text=response.content), "stop_gate")


def run_tools(state: LoopState, deps: TurnDeps) -> Verdict:
    history, results = state.history, state.tool_results
    for index, call in enumerate(state.pending_calls):
        if deps.interrupt.is_set():
            history = _close_interrupted(deps, state.pending_calls[index:], history)
            stopped = replace(state, history=history, tool_results=results, pending_calls=())
            return Break(stopped, "interrupted", deps.interrupt.reason)
        deps.store.mark_tool_running(deps.session_id, call.id)
        result = deps.dispatcher.dispatch(call)
        message = Message(
            role="tool", content=result.content, tool_call_id=call.id, is_error=not result.ok
        )
        deps.store.finish_tool_call(deps.session_id, call.id, result.status, message)
        history, results = (*history, message), (*results, result)
    done = replace(state, history=history, tool_results=results, pending_calls=())
    return Continue(done, "build_context")


def stop_gate(state: LoopState, deps: TurnDeps) -> Verdict:
    if state.nudges >= MAX_NUDGES:
        return Continue(state, "finalize")
    view = TurnView(
        final_text=state.final_text,
        turn_messages=state.history[state.turn_start :],
        tool_results=state.tool_results,
    )
    nudge = evaluate(deps.checkers, view)
    if nudge is None:
        return Continue(state, "finalize")
    message = Message(role="user", content=NUDGE_PREFIX + nudge.message)
    deps.store.append_message(deps.session_id, message)
    nudged = replace(state, history=(*state.history, message), nudges=state.nudges + 1)
    return Continue(nudged, "build_context")


def grace(state: LoopState, deps: TurnDeps) -> Verdict:
    """Satu panggilan tanpa tool untuk merangkum saat anggaran habis (FR-CORE-03)."""
    prompt = Message(role="user", content=GRACE_MESSAGE)
    deps.store.append_message(deps.session_id, prompt)
    history = (*state.history, prompt)
    outcome = _ask_model(deps, history, ())
    if isinstance(outcome, Break):
        return replace(outcome, state=replace(state, history=history))
    state = _account(replace(state, history=history), deps, outcome, task="grace")
    message = Message(role="assistant", content=outcome.response.content)
    deps.store.append_message(deps.session_id, message)
    final = replace(state, history=(*history, message), final_text=message.content)
    return Break(final, "budget_exhausted")


def finalize(state: LoopState, deps: TurnDeps) -> Verdict:
    del deps
    return Return(make_result(state, "completed"))


PHASES: dict[PhaseName, Callable[[LoopState, TurnDeps], Verdict]] = {
    "build_context": build_context,
    "call_model": call_model,
    "run_tools": run_tools,
    "stop_gate": stop_gate,
    "grace": grace,
    "finalize": finalize,
}


# --- pembantu ------------------------------------------------------------------------------


def _ask_model(
    deps: TurnDeps, messages: tuple[Message, ...], tools: tuple[ToolSpec, ...]
) -> LlmResult | Break:
    """Panggil model di thread pekerja; periksa interrupt selagi menunggu."""
    placeholder = LoopState(history=(), turn_start=0)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="taos-model")
    try:
        future = executor.submit(
            deps.model.complete,
            system=deps.prompt_text,
            messages=messages,
            tools=tools,
            max_tokens=deps.max_output_tokens,
        )
        while not wait_futures([future], timeout=deps.poll_interval_s).done:
            if deps.interrupt.is_set():
                # Respons yang datang kemudian dibuang; tidak ada yang disimpan dari panggilan ini.
                return Break(placeholder, "interrupted", deps.interrupt.reason)
        return future.result()
    except Exception as exc:
        _log.warning("model call failed: %s", exc)
        return Break(placeholder, "error", f"{type(exc).__name__}: {exc}")
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _account(state: LoopState, deps: TurnDeps, result: LlmResult, *, task: str) -> LoopState:
    deps.store.record_usage(
        deps.session_id,
        model=result.model,
        task=task,
        usage=result.response.usage,
        cost_usd=result.cost_usd,
        priced=result.priced,
    )
    return replace(
        state, usage=state.usage + result.response.usage, cost_usd=state.cost_usd + result.cost_usd
    )


def _drop_duplicates(calls: tuple[ToolCall, ...]) -> tuple[ToolCall, ...]:
    """Buang tool call kembar (nama + argumen sama) dalam satu respons (FR-CORE-06)."""
    seen: set[str] = set()
    unique: list[ToolCall] = []
    for call in calls:
        key = f"{call.name}:{sorted(call.arguments.items())!r}"
        if key in seen:
            _log.info("dropping duplicate tool call %s (%s)", call.id, call.name)
            continue
        seen.add(key)
        unique.append(call)
    return tuple(unique)


def _close_interrupted(
    deps: TurnDeps, calls: tuple[ToolCall, ...], history: tuple[Message, ...]
) -> tuple[Message, ...]:
    for call in calls:
        message = Message(
            role="tool",
            content='{"ok": false, "error": "interrupted before this tool call ran"}',
            tool_call_id=call.id,
            is_error=True,
        )
        deps.store.finish_tool_call(deps.session_id, call.id, "interrupted", message)
        history = (*history, message)
    return history
