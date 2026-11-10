"""`Agent`: menjalankan giliran demi giliran dalam satu sesi.

Dependensi (model, dispatcher, store) disuntikkan; `core/` tidak mengenal transport konkret.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from taos.core.budget import IterationBudget
from taos.core.interrupt import InterruptFlag
from taos.core.phases import (
    PHASES,
    Break,
    Continue,
    LoopState,
    PhaseName,
    TurnDeps,
    TurnResult,
    make_result,
)
from taos.core.session_store import SessionRecord, SessionStore
from taos.core.stop_gate import StopChecker
from taos.llm.types import Message, ModelClient, ToolSpec
from taos.obs.logging import session_context
from taos.prompt.builder import SystemPrompt
from taos.tools.dispatch import Dispatcher

_log = logging.getLogger("taos.core")


class Compactor(Protocol):
    def maybe_compact(self, store: SessionStore, session_id: str) -> bool: ...

    def trim(self, history: tuple[Message, ...]) -> tuple[Message, ...]: ...


@dataclass(frozen=True)
class AgentSettings:
    max_iterations: int = 50
    max_output_tokens: int = 4096
    poll_interval_s: float = 0.2


class Agent:
    def __init__(  # noqa: PLR0913 - semua keyword-only; ini titik perakitan dependensi
        self,
        *,
        session: SessionRecord,
        prompt: SystemPrompt,
        store: SessionStore,
        model: ModelClient,
        dispatcher: Dispatcher,
        tools: tuple[ToolSpec, ...],
        settings: AgentSettings | None = None,
        stop_checkers: Sequence[StopChecker] = (),
        interrupt: InterruptFlag | None = None,
        context: Callable[[str], str] | None = None,
        compressor: Compactor | None = None,
    ) -> None:
        self._session = session
        self._prompt = prompt
        self._store = store
        self._model = model
        self._dispatcher = dispatcher
        self._tools = tools  # beku per sesi (FR-CORE-07)
        self._settings = settings or AgentSettings()
        self._checkers = tuple(stop_checkers)
        self.interrupt = interrupt or InterruptFlag()
        self._context = context  # memori (FR-MEM-03): blok berpagar ditambahkan ke pesan user
        self._compressor = compressor  # FR-CORE-08, dicek di awal tiap giliran

    @property
    def session_id(self) -> str:
        return self._session.id

    def run_turn(self, user_text: str) -> TurnResult:
        # Tool (mis. propose_order) membaca session_id dari konteks untuk dicatat di intent.
        with session_context(self.session_id):
            return self._run_turn(user_text)

    def _run_turn(self, user_text: str) -> TurnResult:
        self._compact()
        user_text = self._with_context(user_text)
        self._store.append_message(self.session_id, Message(role="user", content=user_text))
        history = self._store.load_messages(self.session_id)
        state = LoopState(history=history, turn_start=len(history) - 1)
        deps = self._deps()
        phase: PhaseName = "build_context"
        while True:
            verdict = PHASES[phase](state, deps)
            if isinstance(verdict, Continue):
                state, phase = verdict.state, verdict.next
            elif isinstance(verdict, Break):
                return make_result(verdict.state, verdict.status, verdict.error)
            else:
                return verdict.result

    def _compact(self) -> None:
        if self._compressor is None:
            return
        try:
            self._compressor.maybe_compact(self._store, self.session_id)
        except Exception:
            _log.exception("context compression failed; turn continues with the full history")

    def _with_context(self, user_text: str) -> str:
        if self._context is None:
            return user_text
        try:
            return self._context(user_text)
        except Exception:
            # Memori pelengkap: gagal membacanya tidak boleh menggagalkan giliran agent.
            _log.exception("memory context failed; turn continues without it")
            return user_text

    def _deps(self) -> TurnDeps:
        return TurnDeps(
            session_id=self.session_id,
            # Objek string yang sama di setiap panggilan; hash dibandingkan dengan yang tersimpan.
            prompt_text=self._prompt.text,
            prompt_sha256=self._session.system_prompt_sha256,
            store=self._store,
            model=self._model,
            dispatcher=self._dispatcher,
            tools=self._tools,
            max_output_tokens=self._settings.max_output_tokens,
            poll_interval_s=self._settings.poll_interval_s,
            checkers=self._checkers,
            interrupt=self.interrupt,
            budget=IterationBudget(self._settings.max_iterations),
            trim=self._compressor.trim if self._compressor is not None else None,
        )
