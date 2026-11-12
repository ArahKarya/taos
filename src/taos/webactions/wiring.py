"""Perakitan aksi web di `taos run` (U3, B60): layanan `ui.action`/`ui.refusal` + eksekutor."""

import logging
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.runtime import TradingRuntime
from taos.webactions.backtests import BacktestJobs, Spawn, spawn_child
from taos.webactions.board_memory import BoardMemoryActions
from taos.webactions.chat import ChatActions, Desk, WebChannel, web_toolsets
from taos.webactions.emergency import EmergencyActions
from taos.webactions.service import ActionService, Handler
from taos.webactions.store import ActionStore
from taos.webactions.strategy_edit import StrategyEdits
from taos.webactions.strategy_status import StatusHook, StrategyStatusActions
from taos.webactions.strategy_versions import VersionStore

_log = logging.getLogger("taos.webactions")


def web_enabled(config: TaosConfig) -> bool:
    """Aksi web hanya bila daemon sendiri dikonfigurasi untuk itu (tailnet + operator)."""
    return config.dashboard.auth == "tailnet" and bool(config.dashboard.operators)


@dataclass(frozen=True)
class WebActions:
    service: ActionService
    jobs: BacktestJobs
    chat: ChatActions

    def handlers(self) -> dict[str, Handler]:
        return self.service.handlers()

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


def build_web_actions(
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    parts: WebParts,
) -> WebActions:
    store = ActionStore(paths.state_db)
    interrupted = store.recover()
    if interrupted:
        _log.warning("%s web action(s) were interrupted by the last shutdown", interrupted)
    jobs = BacktestJobs(paths, spawn=parts.spawn, versions=VersionStore(paths.state_db))
    jobs.recover()
    stack.callback(jobs.close)
    channel = parts.channel or WebChannel(paths.state_db)
    chat = ChatActions(channel, parts.desk, toolsets=web_toolsets(config),
                       allow_trade=config.dashboard.chat_allow_trade)  # fmt: skip
    versions = VersionStore(paths.state_db)
    status = StrategyStatusActions(paths, store, on_change=parts.on_status_change,
                                   edited_since=versions.written_since)  # fmt: skip
    edits = StrategyEdits(paths, config, versions, on_change=parts.on_status_change)
    executors = {
        **EmergencyActions(runtime, config, interrupt=parts.interrupt).executors(),
        **status.executors(),
        **edits.executors(),
        **BoardMemoryActions(paths, config).executors(),
        **jobs.executors(),
        **chat.executors(),
    }
    service = ActionService(paths.name, config, store, executors)
    return WebActions(service, jobs, chat)
