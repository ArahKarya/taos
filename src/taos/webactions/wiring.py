"""Perakitan aksi web di `taos run` (U3, B60): layanan `ui.action`/`ui.refusal` + eksekutor."""

import logging
import os
import threading
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.runtime import TradingRuntime
from taos.settings.store import SettingsStore
from taos.webactions.backtests import BacktestJobs, Spawn, spawn_child
from taos.webactions.board_memory import BoardMemoryActions
from taos.webactions.chat import ChatActions, Desk, WebChannel, web_toolsets
from taos.webactions.emergency import EmergencyActions
from taos.webactions.retention import prune
from taos.webactions.service import ActionService, Handler
from taos.webactions.settings import SettingsActions
from taos.webactions.settings_ops import SettingsOps
from taos.webactions.store import ActionStore
from taos.webactions.strategy_status import StatusHook, StrategyStatusActions

_log = logging.getLogger("taos.webactions")


def web_enabled(config: TaosConfig) -> bool:
    """Aksi web hanya bila daemon sendiri dikonfigurasi untuk itu (tailnet + operator)."""
    return config.dashboard.auth == "tailnet" and bool(config.dashboard.operators)


@dataclass(frozen=True)
class WebActions:
    service: ActionService
    jobs: BacktestJobs
    chat: ChatActions
    settings: SettingsActions | None = None
    ops: SettingsOps | None = None

    def handlers(self) -> dict[str, Handler]:
        found = self.service.handlers()
        if self.ops is not None:
            found["ui.config"] = self.ops.info  # U4a: hash + boolean rahasia, tanpa nilai
        return found

    def info(self) -> dict[str, object]:
        reason = None if self.chat.available else "chat_unavailable"
        return {"chat": {"available": self.chat.available, "reason": reason}}


@dataclass(frozen=True)
class WebParts:
    desk: Desk | None = None
    channel: WebChannel | None = None
    interrupt: Callable[[str], None] | None = None
    on_status_change: StatusHook | None = None
    spawn: Spawn = spawn_child
    # U4a (B61): restart bersih (exit 75) dan lingkungan (INVOCATION_ID systemd).
    request_restart: Callable[[], None] | None = None
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))


def build_web_actions(
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    parts: WebParts,
) -> WebActions:
    store = ActionStore(paths.state_db)
    pruned = prune(paths.state_db, datetime.now(UTC))  # review L9: retensi 180 hari
    if pruned:
        _log.info("pruned %s web action/chat/backtest row(s) older than the retention", pruned)
    interrupted = store.recover()
    if interrupted:
        _log.warning("%s web action(s) were interrupted by the last shutdown", interrupted)
    jobs = BacktestJobs(paths, spawn=parts.spawn)
    jobs.recover()
    stack.callback(jobs.close)
    channel = parts.channel or WebChannel(paths.state_db)
    chat = ChatActions(channel, parts.desk, toolsets=web_toolsets(config),
                       allow_trade=config.dashboard.chat_allow_trade)  # fmt: skip
    settings_store = SettingsStore(paths.state_db)
    settings = SettingsActions(paths, settings_store)
    ops = SettingsOps(paths, config, settings_store, lock=settings.lock,
                      request_restart=parts.request_restart, environ=parts.environ)  # fmt: skip
    stop = threading.Event()
    stack.callback(stop.set)
    settings.serve(stop)
    executors = {
        **settings.executors(),
        **ops.executors(),
        **EmergencyActions(runtime, config, interrupt=parts.interrupt).executors(),
        **StrategyStatusActions(paths, store, on_change=parts.on_status_change).executors(),
        **BoardMemoryActions(paths, config).executors(),
        **jobs.executors(),
        **chat.executors(),
    }
    service = ActionService(paths.name, config, store, executors)
    return WebActions(service, jobs, chat, settings, ops)
