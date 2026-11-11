"""`delegate(role, goal, context)` (FR-SUB-01..04): jalankan child analis, kembalikan AnalystBrief.

- Kedalaman 1: child tidak pernah punya toolset `delegate` (dan tidak ada trade/memori/data
  privat, lihat `FORBIDDEN_TOOLSETS`).
- Paling banyak `max_children` child bersamaan per parent.
- Anggaran iterasi dibagi: kolam per sesi parent; iterasi tiap child mengurangi kolam itu.
- Output child divalidasi sebagai AnalystBrief; tidak valid = kegagalan child.
"""

import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from taos.agents.brief import AnalystBrief, BriefError, parse_brief
from taos.agents.roles import FORBIDDEN_TOOLSETS, RESEARCH_TOPICS, ROLES, Role, child_prompt
from taos.core.loop import Agent, AgentSettings
from taos.core.session_store import SessionStore
from taos.llm.types import ModelClient
from taos.prompt.builder import SystemPrompt
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import RegistryError, ToolRegistry, ToolView

_log = logging.getLogger("taos.agents")
Registrar = Callable[[ToolRegistry], None]
WrapModel = Callable[[ModelClient, str], ModelClient]
# Hook memori parent `on_delegation(role, goal, summary)` (FR-MEM-02); child tetap tanpa memori.
BriefObserver = Callable[[str, str, str], None]
MAX_CHILDREN = 4
ITERATION_POOL = 40
CHILD_ITERATIONS = 8
GOAL_MAX = 200
CONTEXT_MAX = 2000
CHILD_DEADLINE_S = 240  # < CHILD_TIMEOUT_S tool (300 s)
POOL_WINDOW_S = 900
BUSY_WAIT_S = 60  # slot child penuh: biasanya lowong dalam satu-dua menit
BUDGET_WAIT_S = 600
_PLAIN_QUESTION = re.compile(r"[A-Za-z ]{0,80}")


class DelegationError(RuntimeError):
    """Delegasi ditolak atau child gagal; pesannya aman untuk parent."""


class DelegationBusy(DelegationError):  # noqa: N818 - sinyal "coba lagi nanti"
    """Ditolak sementara (budget LLM, kolam iterasi, slot child): coba lagi nanti, bukan gagal.

    `wait_s` = saran jeda sebelum mencoba lagi: slot penuh cepat lowong, budget harian tidak.
    """

    def __init__(self, message: str, *, wait_s: int = BUSY_WAIT_S) -> None:
        super().__init__(message)
        self.wait_s = wait_s


@dataclass(frozen=True)
class DelegationLimits:
    max_children: int = MAX_CHILDREN
    iteration_pool: int = ITERATION_POOL
    child_iterations: int = CHILD_ITERATIONS
    max_output_tokens: int = 2048
    deadline_s: int = CHILD_DEADLINE_S


class Delegator:
    def __init__(  # noqa: PLR0913 - titik perakitan, keyword-only
        self,
        *,
        state_db: Path,
        profile: str,
        model_name: str,
        model: ModelClient,
        registrars: Mapping[str, Registrar],
        symbols: tuple[str, ...] = (),
        wrap_model: WrapModel | None = None,
        limits: DelegationLimits | None = None,
        budget: Callable[[], str | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_brief: BriefObserver | None = None,
    ) -> None:
        self._state_db = state_db
        self._profile = profile
        self._model_name = model_name
        self._model = model
        self._registrars = dict(registrars)
        self._wrap = wrap_model
        self._limits = limits or DelegationLimits()
        self._slots = threading.BoundedSemaphore(self._limits.max_children)
        self._lock = threading.Lock()
        self._remaining = self._limits.iteration_pool
        self._symbols = symbols
        self._budget = budget  # budget LLM harian (R17/NFR-11) dicek sebelum tiap child
        self._clock = clock
        self._window_start = clock()
        self._on_brief = on_brief

    @property
    def toolsets(self) -> frozenset[str]:
        """Toolset yang bisa dirakit untuk child (diperiksa papan pipeline, B49)."""
        return frozenset(self._registrars)

    @property
    def remaining_iterations(self) -> int:
        with self._lock:
            return self._remaining

    def delegate(
        self,
        role: str,
        symbol: str,
        topic: str = "",
        question: str = "",
        context: str = "",
    ) -> dict[str, object]:
        spec = ROLES.get(role)
        if spec is None:
            raise DelegationError(f"unknown role {role!r}; use one of {', '.join(ROLES)}")
        task = self._task(spec, symbol, topic, question, context)
        if self._budget is not None and (reason := self._budget()):
            raise DelegationBusy(f"not now: {reason}", wait_s=BUDGET_WAIT_S)
        iterations = self._reserve()
        if not self._slots.acquire(blocking=False):
            self._refund(iterations)
            raise DelegationBusy(f"at most {self._limits.max_children} analysts at once")
        used = [0]
        try:
            brief = self._run_child(spec, task, iterations, used)
        finally:
            self._slots.release()
            # Jatah yang tidak terpakai selalu kembali, juga saat child gagal (review #99, M1).
            self._refund(iterations - used[0])
        self._observe(role, question.strip() or topic, brief)
        return {"role": role, "symbol": symbol, "brief": brief.model_dump(mode="json")}

    def _observe(self, role: str, goal: str, brief: AnalystBrief) -> None:
        if self._on_brief is None:
            return
        try:
            self._on_brief(role, goal, brief.one_line_summary)
        except Exception:
            # Hook memori gagal: brief tetap sampai ke parent.
            _log.exception("delegation memory hook failed")

    def _task(self, role: Role, symbol: str, topic: str, question: str, context: str) -> str:
        if symbol not in self._symbols:
            raise DelegationError(f"symbol must be one of {', '.join(self._symbols) or '(none)'}")
        if role.receives_context:
            lines = [f"Symbol: {symbol}", f"Goal: {' '.join(question.split())[:GOAL_MAX]}"]
            if context.strip():
                lines.append(
                    f"Context from the portfolio manager:\n{context.strip()[:CONTEXT_MAX]}"
                )
            return "\n\n".join(lines)
        if topic not in RESEARCH_TOPICS:
            raise DelegationError(f"topic must be one of {', '.join(RESEARCH_TOPICS)}")
        if not _PLAIN_QUESTION.fullmatch(question):
            raise DelegationError(
                "research questions may only contain letters and spaces (max 80, no numbers or "
                "links): analysts that browse the web never receive account data"
            )
        base = symbol.split("/", 1)[0]
        extra = f" Focus: {question.strip()}." if question.strip() else ""
        return f"Research {base} ({symbol}), topic: {topic.replace('_', ' ')}.{extra}"

    def _reserve(self) -> int:
        with self._lock:
            now = self._clock()
            if now - self._window_start >= POOL_WINDOW_S:
                # Kolam per jendela (pendekatan per giliran parent): chat panjang tidak mati.
                self._window_start, self._remaining = now, self._limits.iteration_pool
            take = min(self._limits.child_iterations, self._remaining)
            if take <= 0:
                raise DelegationBusy(
                    "delegation iteration budget is used up; try again later",
                    wait_s=POOL_WINDOW_S,
                )
            self._remaining -= take
            return take

    def _refund(self, iterations: int) -> None:
        with self._lock:
            self._remaining = min(self._limits.iteration_pool, self._remaining + max(0, iterations))

    def _run_child(self, role: Role, task: str, iterations: int, used: list[int]) -> AnalystBrief:
        view = self._child_tools(role)
        prompt = SystemPrompt.of(child_prompt(role))
        settings = AgentSettings(
            max_iterations=iterations, max_output_tokens=self._limits.max_output_tokens
        )
        store = SessionStore.open(self._state_db)
        try:
            record = store.create_session(
                profile=self._profile,
                model=self._model_name,
                system_prompt=prompt.text,
                toolsets=role.toolsets,
            )
            model = self._wrap(self._model, record.id) if self._wrap else self._model
            agent = Agent(
                session=record,
                prompt=prompt,
                store=store,
                model=model,
                dispatcher=Dispatcher(view),
                tools=view.specs(),
                settings=settings,
            )
            # Child berhenti sendiri sebelum batas waktu tool parent (review #99, M3).
            deadline = threading.Timer(self._limits.deadline_s, agent.interrupt.set, ("deadline",))
            deadline.daemon = True
            deadline.start()
            try:
                result = agent.run_turn(task)
            finally:
                deadline.cancel()
                store.end_session(record.id)
        finally:
            store.close()
        used[0] = result.iterations
        try:
            return parse_brief(result.text, role.name)
        except BriefError as exc:
            raise DelegationError(f"{role.name} analyst failed: {exc}") from None

    def _child_tools(self, role: Role) -> ToolView:
        registry = ToolRegistry()
        for toolset in role.toolsets:
            if toolset in FORBIDDEN_TOOLSETS:  # pertahanan berlapis: role tidak boleh salah atur
                raise DelegationError(f"role {role.name} may not use toolset {toolset}")
            registrar = self._registrars.get(toolset)
            if registrar is None:
                raise DelegationError(f"toolset {toolset} is not available for {role.name}")
            registrar(registry)
        try:
            view = registry.view(role.toolsets)
        except RegistryError as exc:
            raise DelegationError(f"{role.name} analyst unavailable: {exc}") from None
        leaked = {spec.name for spec in view.specs()} & {"delegate", "propose_order"}
        if leaked:
            raise DelegationError(f"child view must not contain {', '.join(sorted(leaked))}")
        return view
