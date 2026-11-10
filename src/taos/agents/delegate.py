"""`delegate(role, goal, context)` (FR-SUB-01..04): jalankan child analis, kembalikan AnalystBrief.

- Kedalaman 1: child tidak pernah punya toolset `delegate` (dan tidak ada trade/memori/data
  privat, lihat `FORBIDDEN_TOOLSETS`).
- Paling banyak `max_children` child bersamaan per parent.
- Anggaran iterasi dibagi: kolam per sesi parent; iterasi tiap child mengurangi kolam itu.
- Output child divalidasi sebagai AnalystBrief; tidak valid = kegagalan child.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from taos.agents.brief import AnalystBrief, BriefError, parse_brief
from taos.agents.roles import FORBIDDEN_TOOLSETS, ROLES, Role, child_prompt
from taos.core.loop import Agent, AgentSettings
from taos.core.session_store import SessionStore
from taos.llm.types import ModelClient
from taos.prompt.builder import SystemPrompt
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import RegistryError, ToolRegistry, ToolView

Registrar = Callable[[ToolRegistry], None]
WrapModel = Callable[[ModelClient, str], ModelClient]
MAX_CHILDREN = 4
ITERATION_POOL = 40
CHILD_ITERATIONS = 8
GOAL_MAX = 200
CONTEXT_MAX = 2000


class DelegationError(RuntimeError):
    """Delegasi ditolak atau child gagal; pesannya aman untuk parent."""


@dataclass(frozen=True)
class DelegationLimits:
    max_children: int = MAX_CHILDREN
    iteration_pool: int = ITERATION_POOL
    child_iterations: int = CHILD_ITERATIONS
    max_output_tokens: int = 2048


class Delegator:
    def __init__(  # noqa: PLR0913 - titik perakitan, keyword-only
        self,
        *,
        state_db: Path,
        profile: str,
        model_name: str,
        model: ModelClient,
        registrars: Mapping[str, Registrar],
        wrap_model: WrapModel | None = None,
        limits: DelegationLimits | None = None,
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

    @property
    def remaining_iterations(self) -> int:
        with self._lock:
            return self._remaining

    def delegate(self, role: str, goal: str, context: str = "") -> dict[str, object]:
        spec = ROLES.get(role)
        if spec is None:
            raise DelegationError(f"unknown role {role!r}; use one of {', '.join(ROLES)}")
        iterations = self._reserve()
        if not self._slots.acquire(blocking=False):
            self._refund(iterations)
            raise DelegationError(f"at most {self._limits.max_children} analysts at once")
        try:
            used, brief = self._run_child(spec, goal, context, iterations)
        finally:
            self._slots.release()
        self._refund(iterations - used)
        return {"role": role, "brief": brief.model_dump(mode="json")}

    def _reserve(self) -> int:
        with self._lock:
            take = min(self._limits.child_iterations, self._remaining)
            if take <= 0:
                raise DelegationError("delegation iteration budget for this session is used up")
            self._remaining -= take
            return take

    def _refund(self, iterations: int) -> None:
        with self._lock:
            self._remaining += max(0, iterations)

    def _run_child(
        self, role: Role, goal: str, context: str, iterations: int
    ) -> tuple[int, AnalystBrief]:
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
            result = agent.run_turn(_task(role, goal, context))
            store.end_session(record.id)
        finally:
            store.close()
        try:
            return result.iterations, parse_brief(result.text, role.name)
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


def _task(role: Role, goal: str, context: str) -> str:
    lines = [f"Goal: {' '.join(goal.split())[:GOAL_MAX]}"]
    if role.receives_context and context.strip():
        lines.append(f"Context from the portfolio manager:\n{context.strip()[:CONTEXT_MAX]}")
    return "\n\n".join(lines)
