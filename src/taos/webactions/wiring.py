"""Perakitan aksi web di `taos run` (U3, B60): layanan `ui.action`/`ui.refusal` + eksekutor."""

import logging
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.promotion.actions import PromotionActions, PromotionParts
from taos.runtime import TradingRuntime
from taos.webactions.backtests import BacktestJobs, Spawn, spawn_child
from taos.webactions.board_memory import BoardMemoryActions
from taos.webactions.chat import ChatActions, Desk, WebChannel, web_toolsets
from taos.webactions.emergency import EmergencyActions
from taos.webactions.service import ActionService, Handler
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
    promotion: PromotionActions | None = None

    def handlers(self) -> dict[str, Handler]:
        found = self.service.handlers()
        if self.promotion is not None:  # U5 (B63): checklist promosi, hanya-baca
            found["ui.promotion"] = self.promotion.read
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
    promotion: PromotionParts | None = None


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
    jobs = BacktestJobs(paths, spawn=parts.spawn)
    jobs.recover()
    stack.callback(jobs.close)
    channel = parts.channel or WebChannel(paths.state_db)
    chat = ChatActions(channel, parts.desk, toolsets=web_toolsets(config),
                       allow_trade=config.dashboard.chat_allow_trade)  # fmt: skip
    promotion = PromotionActions(paths, config, runtime, parts.promotion)
    executors = {
        **EmergencyActions(runtime, config, interrupt=parts.interrupt).executors(),
        **StrategyStatusActions(paths, store, on_change=parts.on_status_change).executors(),
        **BoardMemoryActions(paths, config).executors(),
        **jobs.executors(),
        **chat.executors(),
        **promotion.executors(),
    }
    service = ActionService(paths.name, config, store, executors)
    return WebActions(service, jobs, chat, promotion)
