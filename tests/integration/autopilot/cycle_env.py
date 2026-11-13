"""Rig siklus autopilot di atas rig U3 sungguhan: eksekutor web, ActionStore, state.db profil.

Yang dipalsukan: model (skrip), fakta kesehatan (nilai tetap), signifikansi live, Telegram (daftar).
"""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from taos.autopilot.cycle import CycleDeps, run_cycle
from taos.autopilot.executor import AutopilotExecutor
from taos.autopilot.preconditions import Health
from taos.autopilot.store import AutopilotStore, sync_state
from taos.config.autopilot_schema import AutopilotConfig
from taos.config.loader import load_config
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import LlmResult, Message, NormalizedResponse, ToolSpec, Usage
from taos.webactions.store import ActionStore
from tests.integration.dashboard.actions_env import Rig, rig

SLOT = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)
HEALTHY = Health(
    kill_scopes=(), reconciliation=(), pending_fees=0, daily_loss_pct=Decimal(0),
    drawdown_pct=Decimal(0), budget_reason=None,
)  # fmt: skip


def reply(*actions: dict[str, Any], summary: str = "cycle") -> str:
    return json.dumps({"actions": list(actions), "summary": summary})


@dataclass
class Cycle:
    rig: Rig
    store: AutopilotStore
    audit: ActionStore
    notices: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    health: Health = HEALTHY
    model: Any = None
    config_changes: dict[str, Any] = field(default_factory=dict[str, Any])

    def run(self, *texts: str, before: Callable[[], object] | None = None) -> str:
        self.model = _Model([NormalizedResponse(t, (), "stop", Usage(1, 1), "m") for t in texts],
                            before)  # fmt: skip
        config = load_config(self.rig.paths.config)
        autopilot = AutopilotConfig(enabled=True, **self.config_changes)
        config = config.model_copy(update={"autopilot": autopilot})
        executor = AutopilotExecutor(self.rig.paths.name, self.rig.paths.skills, self.audit,
                                     self.rig.web.executors)  # fmt: skip
        deps = CycleDeps(self.rig.paths, config, self.store, self.audit, executor, self.model,
                         lambda: self.health, lambda _n: None,
                         lambda level, text: self.notices.append((level, text)))  # fmt: skip
        return run_cycle(deps, SLOT)

    def ui_actions(self) -> list[tuple[Any, ...]]:
        import sqlite3  # noqa: PLC0415

        conn = sqlite3.connect(self.rig.paths.state_db)
        try:
            return conn.execute(
                "SELECT action, login, source, status, result_code FROM ui_actions"
                " WHERE login = 'autopilot' ORDER BY created_at, rowid"
            ).fetchall()
        finally:
            conn.close()

    def decisions(self) -> list[dict[str, object]]:
        return list(reversed(self.store.recent(50)))


class _Model(ScriptedModelClient):
    def __init__(
        self, responses: list[NormalizedResponse], before: Callable[[], object] | None
    ) -> None:
        super().__init__(responses)
        self._before = before

    def complete(
        self,
        *,
        system: str,
        messages: tuple[Message, ...],
        tools: tuple[ToolSpec, ...] = (),
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LlmResult:
        if self._before is not None:
            self._before()
        return super().complete(system=system, messages=messages, tools=tools, model=model,
                                max_tokens=max_tokens)  # fmt: skip


@contextmanager
def cycle(**changes: Any) -> Iterator[Cycle]:
    with rig() as built:
        assert built.web.store is not None
        store = AutopilotStore(built.paths.state_db, built.paths.name)
        sync_state(store, True)
        yield replace(Cycle(built, store, built.web.store), **changes)
