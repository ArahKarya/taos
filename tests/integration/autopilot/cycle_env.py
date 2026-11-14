"""Rig siklus autopilot di atas rig U3 sungguhan: eksekutor web, ActionStore, state.db profil.

Yang dipalsukan: model (skrip), fakta kesehatan (nilai tetap), signifikansi live, Telegram (daftar).
"""

import hashlib
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from taos.autopilot.cycle import CycleDeps, run_cycle
from taos.autopilot.executor import AutopilotExecutor
from taos.autopilot.preconditions import Health
from taos.autopilot.store import AutopilotStore, sync_state
from taos.config.autopilot_schema import AutopilotConfig
from taos.config.loader import load_config
from taos.config.profile import ProfilePaths
from taos.journal import db
from taos.journal.db import transaction
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import LlmResult, Message, NormalizedResponse, ToolSpec, Usage
from taos.settings.store import SettingsStore
from taos.webactions.service import Executor
from taos.webactions.settings_ops import SettingsOps
from taos.webactions.store import ActionStore
from tests.integration.dashboard.actions_env import Rig, rig

SLOT = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)
SYSTEMD = {"INVOCATION_ID": "0123456789abcdef"}  # sama dengan test daemon-restart U4a
HEALTHY = Health(
    kill_scopes=(), reconciliation=(), pending_fees=0, daily_loss_pct=Decimal(0),
    drawdown_pct=Decimal(0), budget_reason=None,
)  # fmt: skip


def seed_overfit(paths: ProfilePaths) -> None:
    """Backtest selesai yang lolos gerbang anti-overfitting untuk teks tiap strategi sekarang
    (test aktivasi tidak sedang menguji gerbang itu; lihat `test_overfit_gate`)."""
    block = {"trades": 60, "fee_bps": "10", "slippage_bps": "5",
             "dsr": {"probability": "0.9900", "observations": 60},
             "monte_carlo": {"drawdown_p95_pct": "10.00"}}  # fmt: skip
    now = datetime.now(UTC).isoformat()
    with closing(db.open_database(paths.state_db, "state")) as conn, transaction(conn):
        for path in sorted(paths.skills.glob("*/SKILL.md")):
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            result = json.dumps({"overfit": block, "trial": {"spec_sha": sha}})
            params = json.dumps({"from": "2026-01-01", "to": "2026-06-01"})
            conn.execute(
                "INSERT OR IGNORE INTO backtest_jobs (id, strategy, mode, params, status,"
                " created_at, finished_at, summary, result) VALUES (?, ?, 'walkforward', ?,"
                " 'done', ?, ?, '{}', ?)",
                (f"bt-ovf-{sha[:16]}", path.parent.name, params, now, now, result),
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
    # Kait exit `daemon-restart` (U4a): dipanggil oleh Timer SettingsOps, bukan exit sungguhan.
    environ: dict[str, str] = field(default_factory=lambda: dict(SYSTEMD))
    restarts: list[str] = field(default_factory=list[str])
    restarted: threading.Event = field(default_factory=threading.Event)
    shift: timedelta = timedelta(0)  # jam siklus maju (state.db append-only: tidak diubah mundur)
    # Fakta kesehatan per panggilan (review L1) dan blok `autopilot` di berkas (review L2).
    health_fn: Callable[[], Health] | None = None
    file_autopilot: AutopilotConfig | None = None

    def _restart(self) -> None:
        self.restarts.append("restart")
        self.restarted.set()

    def executors(self) -> dict[str, Executor]:
        """Eksekutor web rig + `daemon-restart` sungguhan dengan kait exit test."""
        paths = self.rig.paths
        ops = SettingsOps(paths, load_config(paths.config), SettingsStore(paths.state_db),
                          lock=threading.Lock(), request_restart=self._restart,
                          environ=self.environ)  # fmt: skip
        return {**self.rig.web.executors, **ops.executors()}

    def deps(self, *texts: str, before: Callable[[], object] | None = None) -> CycleDeps:
        self.model = _Model([NormalizedResponse(t, (), "stop", Usage(1, 1), "m") for t in texts],
                            before)  # fmt: skip
        config = load_config(self.rig.paths.config)
        autopilot = AutopilotConfig(enabled=True, **self.config_changes)
        config = config.model_copy(update={"autopilot": autopilot})
        executor = AutopilotExecutor(self.rig.paths.name, self.rig.paths.skills, self.audit,
                                     self.executors())  # fmt: skip
        return CycleDeps(self.rig.paths, config, self.store, self.audit, executor, self.model,
                         self.health_fn or (lambda: self.health), lambda _n: None,
                         lambda level, text: self.notices.append((level, text)),
                         lambda: datetime.now(UTC) + self.shift,
                         lambda: self.file_autopilot or autopilot)  # fmt: skip

    def seed_overfit(self) -> None:
        seed_overfit(self.rig.paths)

    def run(self, *texts: str, before: Callable[[], object] | None = None) -> str:
        self.seed_overfit()
        return run_cycle(self.deps(*texts, before=before), SLOT)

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
