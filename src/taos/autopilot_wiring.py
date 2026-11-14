"""Perakitan autopilot di `taos run` (A1, B66): job `autopilot` tiap `interval_minutes`.

Di sini (bukan di paket `taos.autopilot`) fakta daemon dibaca: kill switch dan journal OMS, budget
LLM, signifikansi Q1, outbox Telegram. Paket autopilot sendiri tidak mengimpor OMS, venue, penulis
config, atau riset (test arsitektur). Gagal merakit autopilot tidak pernah menghentikan trading.
"""

import logging
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.autopilot.cycle import CycleDeps, run_cycle
from taos.autopilot.executor import AutopilotExecutor
from taos.autopilot.gather import Significance
from taos.autopilot.preconditions import Health
from taos.autopilot.store import AutopilotStore, sync_state
from taos.autopilot.view import JOB_NAME
from taos.backtest.fees import default_fee
from taos.config.autopilot_schema import AutopilotConfig
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import SecretsError, load_secrets
from taos.cost_tracking import CostRecordingModel
from taos.eval.live_significance import evaluate
from taos.gateway.notices import Notice, wanted
from taos.gateway.outbox import queue_texts
from taos.journal.decimal_codec import from_db
from taos.llm.client import LlmClient
from taos.llm.types import ModelClient
from taos.llm_budget import budget_exhausted
from taos.oms.costs import LlmCostLedger
from taos.oms.pnl import PNL_INTERVAL_S
from taos.oms.reconcile import RECONCILE_MAX_AGE_S
from taos.promotion.actions import runtime_probes
from taos.runtime import RuntimeConfigError, TradingRuntime
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job, Scheduler
from taos.webactions.backtests import BacktestJobs
from taos.webactions.service import Executor
from taos.webactions.store import ActionStore
from taos.webactions.strategy_edit import StrategyEdits
from taos.webactions.strategy_status import StatusHook, StrategyStatusActions
from taos.webactions.strategy_versions import VersionStore

_log = logging.getLogger("taos.autopilot")
_HUNDRED = Decimal(100)
# Review M5: snapshot PnL lebih tua dari dua interval = ekuitas tak diketahui (siklus dilewati).
MAX_SNAPSHOT_AGE = timedelta(seconds=2 * PNL_INTERVAL_S)


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class AutopilotParts:
    """Dari perakitan daemon: eksekutor web (bila aksi web aktif) dan titik injeksi test."""

    executors: Mapping[str, Executor] | None = None
    audit: ActionStore | None = None
    model: ModelClient | None = None
    on_status_change: StatusHook | None = None
    # Tanpa aksi web: eksekutor `daemon-restart` U4a yang dirakit `taos run` (exit 75, systemd).
    restart: Executor | None = None
    clock: Callable[[], datetime] = _utcnow


def health_probe(
    paths: ProfilePaths, config: TaosConfig, runtime: TradingRuntime, clock: Callable[[], datetime]
) -> Callable[[], Health]:
    probes = runtime_probes(paths, config, runtime)
    venues = () if config.mode == "paper" else (runtime.venue.name,)

    def probe() -> Health:
        now = clock()
        loss, drawdown = _losses(runtime, now)
        return Health(
            kill_scopes=probes.kill_scopes(),
            reconciliation=tuple((v, _reconciled(probes.reconciliation(v), now)) for v in venues),
            pending_fees=sum(probes.pending_fees(v) for v in venues),
            daily_loss_pct=loss, drawdown_pct=drawdown,
            budget_reason=budget_exhausted(runtime.oms, config),
        )  # fmt: skip

    return probe


def _reconciled(found: tuple[str, datetime] | None, now: datetime) -> str | None:
    if found is None:
        return None
    status, at = found
    return "stale" if (now - at).total_seconds() > RECONCILE_MAX_AGE_S else status


def _losses(runtime: TradingRuntime, now: datetime) -> tuple[Decimal | None, Decimal | None]:
    """(rugi hari ini %, drawdown %) dari snapshot PnL terakhir; tanpa snapshot SEGAR (<= dua
    interval snapshot) = tak terukur, jadi gerbang rugi tidak pernah lolos dengan ekuitas basi."""
    oms = runtime.oms
    with oms.lock:
        row = oms.journal.connection.execute(
            "SELECT equity, at FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
        ).fetchone()
        start, peak = oms.journal.day_start_and_peak(now)
    if row is None or start is None or peak is None or start <= 0 or peak <= 0:
        return None, None
    if now - datetime.fromisoformat(str(row[1])) > MAX_SNAPSHOT_AGE:
        return None, None
    equity = from_db(row[0])
    return (start - equity) / start * _HUNDRED, (peak - equity) / peak * _HUNDRED


def _notify(paths: ProfilePaths, config: TaosConfig) -> Callable[[str, str], None]:
    telegram = config.gateway.telegram

    def notify(level: str, text: str) -> None:
        notice = Notice("errors" if level == "errors" else "trades", text)
        if not telegram.allowed_user_ids:
            if level == "errors":  # tetap terlihat di journal systemd
                _log.warning("Telegram is not configured; autopilot notice not sent: %s",
                             text[:300])  # fmt: skip
            return
        if not wanted(notice, telegram.notify_level):
            return
        try:
            queue_texts(paths.state_db, telegram.allowed_user_ids, [text[:3400]])
        except Exception:
            _log.exception("could not queue the autopilot notice")

    return notify


def _file_config(paths: ProfilePaths) -> Callable[[], AutopilotConfig | None]:
    """Blok `autopilot` di config.yaml sekarang (siklus hanya memakai bagian yang lebih ketat)."""

    def read() -> AutopilotConfig | None:
        try:
            return load_config(paths.config).autopilot
        except ConfigError:
            return None

    return read


def _significance(paths: ProfilePaths, clock: Callable[[], datetime]) -> Significance:
    def read(strategy: str) -> Mapping[str, object] | None:
        return evaluate(paths.name, strategy, now=clock()).to_dict()

    return read


def _executors(
    paths: ProfilePaths, config: TaosConfig, stack: ExitStack, parts: AutopilotParts
) -> tuple[Mapping[str, Executor], ActionStore]:
    """Eksekutor web yang sudah dirakit; tanpa aksi web, kelas yang SAMA dirakit di sini."""
    store = parts.audit or ActionStore(paths.state_db)
    if parts.executors is not None:
        return parts.executors, store
    versions = VersionStore(paths.state_db)
    jobs = BacktestJobs(paths, versions=versions)
    stack.callback(jobs.close)
    status = StrategyStatusActions(paths, store, on_change=parts.on_status_change,
                                   edited_since=versions.written_since)  # fmt: skip
    edits = StrategyEdits(paths, config, versions, on_change=parts.on_status_change)
    restart = {"daemon-restart": parts.restart} if parts.restart is not None else {}
    return {**status.executors(), **edits.executors(), **jobs.executors(), **restart}, store


def _model(
    paths: ProfilePaths, config: TaosConfig, runtime: TradingRuntime, model: ModelClient | None
) -> ModelClient:
    inner = model or LlmClient.from_config(config, load_secrets(paths.env))
    ledger = LlmCostLedger.for_oms(runtime.oms)
    return CostRecordingModel(inner, ledger, session_id=f"autopilot:{paths.name}", task="autopilot")


def _min_fee(config: TaosConfig) -> Decimal | None:
    """Fee venue paper profil = lantai biaya bukti anti-overfitting (None bila tak ada venue)."""
    try:
        return default_fee(config)[0]
    except (RuntimeConfigError, KeyError):
        return None


def build_autopilot(
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    parts: AutopilotParts,
) -> Job | None:
    """Job `autopilot`, atau None (mati di config / state bukan `on`)."""
    store = AutopilotStore(paths.state_db, paths.name, clock=parts.clock)
    state = sync_state(store, config.autopilot.enabled)
    if not config.autopilot.enabled or state.state != "on":
        return None
    try:
        model = _model(paths, config, runtime, parts.model)
    except (SecretsError, KeyError, ValueError) as exc:
        store.set_state("halted", f"no LLM provider key ({type(exc).__name__})")
        return None
    executors, audit = _executors(paths, config, stack, parts)
    executor = AutopilotExecutor(paths.name, paths.skills, audit, executors, clock=parts.clock)
    deps = CycleDeps(paths, config, store, audit, executor, model,
                     health_probe(paths, config, runtime, parts.clock),
                     _significance(paths, parts.clock), _notify(paths, config),
                     parts.clock, _file_config(paths), _min_fee(config))  # fmt: skip
    schedule = Schedule.parse(f"{config.autopilot.interval_minutes}m")
    return Job(JOB_NAME, schedule, lambda slot: run_cycle(deps, slot))


def serve_autopilot(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    *,
    write: Callable[[str], None],
    parts: AutopilotParts,
) -> Scheduler | None:
    """Penjadwal sendiri untuk satu job (ledger `scheduler_runs` yang sama, slot anti-ganda)."""
    try:
        job = build_autopilot(paths, config, runtime, stack, parts)
        if job is None:
            if config.autopilot.enabled:
                write("Autopilot not running: its state is not on (see taos autopilot status)")
            return None
        scheduler = Scheduler(paths.state_db, [job])
    except Exception as exc:
        _log.exception("autopilot could not start")
        write(f"Autopilot off: {type(exc).__name__} (see logs); trading is unaffected")
        return None
    scheduler.start()
    stack.callback(scheduler.close)
    write(f"Autopilot ON (DANGEROUS): every {config.autopilot.interval_minutes} min,"
          f" max {config.autopilot.max_active} active strategies")  # fmt: skip
    return scheduler
