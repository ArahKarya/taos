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
from taos.promotion.actions import PromotionActions, PromotionParts
from taos.promotion.journal import PromotionJournal
from taos.runtime import TradingRuntime
from taos.settings.fields import DELAY_MODES
from taos.settings.store import SettingsStore
from taos.webactions.autopilot_off import AutopilotOffActions
from taos.webactions.autopilot_run_now import AutopilotRunNowActions
from taos.webactions.backtests import BacktestJobs, Spawn, spawn_child
from taos.webactions.board_memory import BoardMemoryActions
from taos.webactions.chat import ChatActions, Desk, WebChannel, web_toolsets
from taos.webactions.emergency import EmergencyActions
from taos.webactions.retention import prune
from taos.webactions.service import ActionService, Executor, Handler
from taos.webactions.settings import SettingsActions
from taos.webactions.settings_ops import SettingsOps
from taos.webactions.store import ActionStore
from taos.webactions.strategy_edit import StrategyEdits
from taos.webactions.strategy_status import StatusHook, StrategyStatusActions
from taos.webactions.strategy_versions import VersionStore

_log = logging.getLogger("taos.webactions")


def _utcnow() -> datetime:
    return datetime.now(UTC)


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
    promotion: PromotionActions | None = None
    # A1 (B66): autopilot memakai eksekutor yang SAMA (strategi, backtest) dan ActionStore audit.
    executors: Mapping[str, Executor] = field(default_factory=dict[str, Executor])
    store: ActionStore | None = None

    def handlers(self) -> dict[str, Handler]:
        found = self.service.handlers()
        if self.ops is not None:
            found["ui.config"] = self.ops.info  # U4a: hash + boolean rahasia, tanpa nilai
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
    # U4a (B61): restart bersih (exit 75) dan lingkungan (INVOCATION_ID systemd).
    request_restart: Callable[[], None] | None = None
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))


def _settings(
    paths: ProfilePaths, config: TaosConfig, stack: ExitStack, parts: WebParts
) -> tuple[SettingsActions, SettingsOps]:
    """U4a (B61): penulis setelan/kunci + pekerja penerap pelonggaran tertunda."""
    # Satu jam daemon untuk setelan dan promosi: jendela 24 jam gerbang `no_recent_loosening`
    # (review M2) dan cool-off promosi diukur dengan jam yang sama.
    clock = parts.promotion.clock if parts.promotion else _utcnow
    settings_store = SettingsStore(paths.state_db, clock=clock)
    journal = PromotionJournal(paths.state_db, clock=clock)

    def promotion_pending() -> bool:  # review M2: stage shadow -> live_micro sedang menunggu
        stage = journal.open_stage()
        return stage is not None and stage.to_mode in DELAY_MODES

    settings = SettingsActions(paths, settings_store, clock=clock, running_mode=config.mode,
                               promotion_pending=promotion_pending)  # fmt: skip
    ops = SettingsOps(paths, config, settings_store, lock=settings.lock,
                      request_restart=parts.request_restart, environ=parts.environ,
                      clock=clock, delay_reason=settings.delay_reason)  # fmt: skip
    stop = threading.Event()
    stack.callback(stop.set)
    settings.serve(stop)
    return settings, ops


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
    jobs = BacktestJobs(paths, spawn=parts.spawn, versions=VersionStore(paths.state_db))
    jobs.recover()
    stack.callback(jobs.close)
    channel = parts.channel or WebChannel(paths.state_db)
    chat = ChatActions(channel, parts.desk, toolsets=web_toolsets(config),
                       allow_trade=config.dashboard.chat_allow_trade)  # fmt: skip
    settings, ops = _settings(paths, config, stack, parts)
    versions = VersionStore(paths.state_db)
    status = StrategyStatusActions(paths, store, on_change=parts.on_status_change,
                                   edited_since=versions.written_since)  # fmt: skip
    edits = StrategyEdits(paths, config, versions, on_change=parts.on_status_change)
    promotion = PromotionActions(paths, config, runtime, parts.promotion, write_lock=settings.lock)
    executors = {
        **settings.executors(),
        **ops.executors(),
        **EmergencyActions(runtime, config, interrupt=parts.interrupt).executors(),
        **status.executors(),
        **edits.executors(),
        **BoardMemoryActions(paths, config).executors(),
        **jobs.executors(),
        **chat.executors(),
        **promotion.executors(),
        **AutopilotOffActions(paths).executors(),
        **AutopilotRunNowActions(paths).executors(),
    }
    service = ActionService(paths.name, config, store, executors)
    return WebActions(service, jobs, chat, settings, ops, promotion, executors, store)
