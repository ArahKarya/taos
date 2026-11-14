"""`taos run --profile <p>`: proses foreground yang menjalankan strategi aktif di paper (F2-8).

Merakit market data, paper venue, OMS, stop guardian, monitor kill switch, dan penjadwal strategi.
Padanan daemon (F4) menyusul; sampai saat itu proses ini dihentikan dengan Ctrl-C atau SIGTERM.
Sesi LLM hanya dibuat jika ada strategi `llm_filter` / `llm_full`.
"""

import logging
import os
import signal
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

import httpx

from taos.autopilot_wiring import AutopilotParts, serve_autopilot
from taos.board_scope import live_board_build
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.config.secrets import SecretsError, load_secrets
from taos.config.share import is_shared, share_profile
from taos.core.session_store import SessionStore
from taos.event_wiring import build_event_source
from taos.gateway.agent_chat import AgentDesk, build_agent_factory, restricted_toolsets
from taos.gateway.base import MessageChannel
from taos.gateway.commands import CommandRouter
from taos.gateway.notifier import Notifier
from taos.gateway.outbox import Outbox, queue_and_wait, queue_texts
from taos.gateway.service import GatewayService
from taos.gateway.telegram import TelegramAdapter
from taos.heartbeat import serve_heartbeat
from taos.live_runtime import ClientFactory, build_live_runtime, default_client
from taos.llm.client import LlmClient
from taos.llm.types import ModelClient
from taos.llm_budget import budget_exhausted
from taos.marketdata.source import MarketDataSource
from taos.memory.review import BackgroundReviewer
from taos.obs.logging import configure_logging, shutdown_logging
from taos.oms.clock_drift import CLOCK_CHECK_INTERVAL_S, ClockDriftMonitor
from taos.pipeline.wiring import serve_board
from taos.privsep import DASHBOARD_USER
from taos.rpc.handlers import DaemonControl, daemon_handlers
from taos.rpc.peercred import dashboard_user, ui_allowed_uids
from taos.rpc.server import (
    UI_MAX_CONNECTIONS,
    RpcServer,
    RpcUnavailableError,
    socket_path,
    ui_socket_path,
)
from taos.rpc.ui_handlers import ui_handlers
from taos.runtime import RuntimeConfigError, TradingRuntime, build_paper_runtime, profile_lock
from taos.scheduler.daemon import serve_scheduler
from taos.scheduler.ledger import RunLedger
from taos.settings import guard
from taos.settings.store import SettingsStore
from taos.shutdown import ShutdownWarning, cancel_entries, open_positions
from taos.skills.activation import reviewed
from taos.skills.loader import LoadReport, Strategy, load_strategies, prompt_index
from taos.skills.runner import StepResult, StrategyRunner
from taos.strategy_agent import StrategyAgents
from taos.tools.builtin.trading_context import TradingContext
from taos.webactions.chat import WebChannel, web_factory_for
from taos.webactions.service import Executor
from taos.webactions.settings_ops import RESTART_EXIT_CODE, SettingsOps
from taos.webactions.wiring import WebActions, WebParts, build_web_actions, web_enabled
from taos.webhook.wiring import serve_webhook

_log = logging.getLogger("taos.run")
TICK_INTERVAL_S = 1.0
_QUIET = frozenset({"no_signal", "ignored", "no_data"})
RUN_MODES = frozenset({"paper", "shadow", "live_micro"})
SHUTDOWN_NOTICE_WAIT_S = 3.0  # outbox mengirim tiap <= 1 s; batas agar shutdown tidak tertahan


class RunError(Exception):
    """Kegagalan startup yang dilaporkan ke operator dengan exit code 1."""


@dataclass(frozen=True)
class RunOptions:
    profile: str
    tick_interval_s: float = TICK_INTERVAL_S


def run_profile(  # noqa: PLR0913 - injeksi untuk test, semua keyword-only
    options: RunOptions,
    *,
    write: Callable[[str], None] = print,
    market_source: MarketDataSource | None = None,
    model: ModelClient | None = None,
    stop: threading.Event | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    client_factory: ClientFactory = default_client,
    telegram_client: httpx.Client | None = None,
    heartbeat_client: httpx.Client | None = None,
) -> int:
    stop = stop or threading.Event()
    restart = threading.Event()
    try:
        paths, config = _load(options.profile, write)
    except RunError as exc:
        write(f"Error: {exc}")
        return 1
    configure_logging(paths.logs)

    def request_restart() -> None:  # U4a: aksi web `daemon-restart`, systemd menyalakan lagi
        restart.set()
        stop.set()

    try:
        with ExitStack() as stack:
            runner, warning = _assemble(
                paths, config, stack, write=write, source=market_source, model=model,
                client_factory=client_factory,
                clients=_Clients(telegram=telegram_client, heartbeat=heartbeat_client,
                                 request_restart=request_restart),
            )  # fmt: skip
            # Guard U4a: semua komponen sudah start dengan berkas ini -> perubahan web terbukti.
            guard.confirm(paths)
            stack.enter_context(_stop_on_signals(stop))
            write(f"TAOS run · profile {paths.name} · mode {config.mode} · Ctrl-C to stop")
            _loop(runner, stop, options.tick_interval_s, clock, write)
        for line in warning.lines:  # FR-CLI-04: stop guardian mati bersama proses ini
            write(line)
        if restart.is_set():
            write(f"Restart requested (web or autopilot): exiting with code {RESTART_EXIT_CODE}.")
            return RESTART_EXIT_CODE
        return 0
    except RunError as exc:
        write(f"Error: {exc}")
        return 1
    finally:
        shutdown_logging()


def _load(profile: str, write: Callable[[str], None]) -> tuple[ProfilePaths, TaosConfig]:
    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        raise RunError(str(exc)) from None
    if not paths.config.exists():
        raise RunError(f"profile '{profile}' not found; create it with: taos init {profile}")
    # U4a (B61): perubahan web yang tidak bisa start dikembalikan ke backup sebelum dimuat.
    recovered = guard.recover_and_record(paths)
    if recovered is not None and recovered.rolled_back:
        write(f"Web settings change rolled back ({recovered.reason}); restored"
              f" {', '.join(recovered.restored)}.")  # fmt: skip
    elif recovered is not None:
        write(f"Web settings change NOT rolled back ({recovered.reason}): {recovered.skipped}")
    try:
        config = load_config(paths.config)
    except ConfigError as exc:
        raise RunError(f"{exc}\nRun: taos doctor --profile {profile}") from None
    if config.mode not in RUN_MODES:
        raise RunError(
            f"taos run supports {', '.join(sorted(RUN_MODES))}; full live needs the live capital"
            " decision (T3)"
        )
    return paths, config


def _assemble(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    stack: ExitStack,
    *,
    write: Callable[[str], None],
    source: MarketDataSource | None,
    model: ModelClient | None,
    client_factory: ClientFactory,
    clients: "_Clients",
) -> tuple[StrategyRunner, ShutdownWarning]:
    report = load_strategies(paths.skills)
    for path, error in report.errors:
        write(f"Skipped strategy {path.parent.name}: {error}")
    active = _runnable(report.runnable(), config, write, paths.state_db)
    try:
        stack.enter_context(profile_lock(paths))
        runtime = _runtime(paths, config, source=source, client_factory=client_factory, write=write)
    except RuntimeConfigError as exc:
        raise RunError(str(exc)) from None
    except Exception as exc:  # startup lain: pesan jelas, bukan traceback (review #36, L6)
        _log.exception("runtime startup failed")
        raise RunError(f"runtime failed to start: {type(exc).__name__}: {exc}") from None
    stack.callback(runtime.close)
    trading = _trading_context(runtime, config)
    agents = _agents(paths, config, stack, trading=trading, active=active, model=model)
    # Ledger eksekusi (FR-SCH-02): slot strategi tidak dijalankan ulang setelah restart (#71).
    ledger = RunLedger.open(paths.state_db)
    stack.callback(ledger.close)
    # Sumber `event` (B52): tanpa kunci LLM tetap dirakit, tetapi nonaktif (fail-closed).
    events = build_event_source(paths, config, stack, oms=runtime.oms, strategies=active,
                                model=model, write=write)  # fmt: skip
    try:
        runner = StrategyRunner(
            ledger=ledger,
            oms=runtime.oms,
            market=runtime.market,
            venue=trading.venue,
            strategies=active,
            reviewer=agents.review if agents else None,
            full_decider=agents.decide if agents else None,
            events=events,
        )
    except ValueError as exc:
        raise RunError(f"strategy setup refused: {exc}") from None
    runtime.start()
    if config.shutdown.cancel_open_entries:
        # Didaftarkan di sini (LIFO): berjalan setelah scheduler/gateway berhenti, sebelum runtime.
        stack.callback(lambda: _cancel_entries_on_shutdown(runtime, write))
    _serve_rpc(paths, runtime, stack, write)
    # U3 (B60): chat web memakai desk operator yang sama dengan Telegram (kanal bersama).
    channel = WebChannel(paths.state_db) if web_enabled(config) else None
    desk = _serve_gateway(paths, config, runtime, stack, write, client=clients.telegram,
                          model=model, web=channel)  # fmt: skip
    scheduler = serve_scheduler(
        paths, config, runtime, stack, write=write, desk=desk,
        on_status_change=runner.update_status,
    )  # fmt: skip
    # Webhook masuk (B54): mati secara default; hanya membangunkan, tidak pernah order.
    serve_webhook(paths, config, stack, scheduler=scheduler, desk=desk, write=write)
    # Papan pipeline (F8, B49): hanya analisis/usulan; gagal start tidak menghentikan trading.
    # Shadow/live (B57): pekerja tanpa OMS/venue/kunci, bagian budget, berhenti saat kill switch.
    board = None if config.mode == "paper" else live_board_build(paths, config, runtime, stack,
                                                                  model=model)  # fmt: skip
    serve_board(paths, config, runtime, stack, write=write, model=model, build=board)
    serve_heartbeat(paths, config, runtime, stack, write=write, client=clients.heartbeat)
    web = _serve_web(paths, config, runtime, stack, write, parts=WebParts(
        desk=desk, channel=channel, interrupt=desk.interrupt if desk is not None else None,
        on_status_change=runner.update_status, request_restart=clients.request_restart,
    ))  # fmt: skip
    # A1 (B66): autopilot memakai eksekutor web yang sama (atau kelas yang sama tanpa aksi web).
    serve_autopilot(paths, config, runtime, stack, write=write, parts=AutopilotParts(
        executors=web.executors if web else None, audit=web.store if web else None, model=model,
        on_status_change=runner.update_status,
        restart=None if web else _restart_executor(paths, config, clients.request_restart),
    ))  # fmt: skip
    write(_summary(report, active))
    # Terakhir didaftarkan = pertama dijalankan saat shutdown: posisi dibaca dan peringatan
    # diantrikan selagi outbox Telegram masih hidup.
    warning = ShutdownWarning(lambda: open_positions(runtime.oms),
                              notify=_shutdown_notify(paths, config))  # fmt: skip
    stack.callback(warning.capture)
    return runner, warning


def _restart_executor(
    paths: ProfilePaths, config: TaosConfig, request_restart: Callable[[], None] | None
) -> Executor:
    """A1: `daemon-restart` U4a untuk autopilot di daemon tanpa aksi web (exit 75 yang sama)."""
    ops = SettingsOps(paths, config, SettingsStore(paths.state_db), lock=threading.Lock(),
                      request_restart=request_restart, environ=dict(os.environ))  # fmt: skip
    return ops.executors()["daemon-restart"]


def _serve_web(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    write: Callable[[str], None],
    *,
    parts: WebParts,
) -> WebActions | None:
    """Socket UI; aksi web hanya bila config daemon sendiri mengizinkan (tailnet + operators)."""
    if not web_enabled(config):
        serve_ui_rpc(paths, runtime, stack, write)
        return None
    try:
        web = build_web_actions(paths, config, runtime, stack, parts)
    except Exception as exc:  # aksi web tidak boleh menghentikan trading
        _log.exception("web actions could not start")
        write(f"Web actions off: {type(exc).__name__} (see logs); the dashboard stays read-only")
        serve_ui_rpc(paths, runtime, stack, write)
        return None
    if serve_ui_rpc(paths, runtime, stack, write, web.handlers(), web.info) is not None:
        write(f"Web actions on for {len(config.dashboard.operators)} Tailscale operator(s)"
              " (through rpc-ui.sock; taos kill from the CLI always works)")  # fmt: skip
    return web


@dataclass(frozen=True)
class _Clients:
    """Klien HTTP yang bisa disuntik test (tanpa jaringan)."""

    telegram: httpx.Client | None = None
    heartbeat: httpx.Client | None = None
    request_restart: Callable[[], None] | None = None


def _cancel_entries_on_shutdown(runtime: TradingRuntime, write: Callable[[str], None]) -> None:
    count = cancel_entries(runtime.oms)
    if count:
        write(f"Cancelled {count} open entry order(s) (shutdown.cancel_open_entries).")


def _shutdown_notify(paths: ProfilePaths, config: TaosConfig) -> Callable[[str], None] | None:
    telegram = config.gateway.telegram
    recipients = telegram.allowed_user_ids
    if telegram.notify_level == "none" or not recipients:
        return None

    def notify(text: str) -> None:
        if not queue_and_wait(paths.state_db, recipients, [text], timeout_s=SHUTDOWN_NOTICE_WAIT_S):
            _log.warning("shutdown notice still queued; it is sent when TAOS starts again")

    return notify


def _runnable(
    active: tuple[Strategy, ...],
    config: TaosConfig,
    write: Callable[[str], None],
    state_db: Path | None = None,
) -> tuple[Strategy, ...]:
    """FR-SKL-03: strategi buatan agent hanya di paper, dan hanya versi yang ditinjau operator
    lewat `taos skill activate` (hash file cocok). Fail-closed: dilewati, bukan dijalankan."""
    runnable: list[Strategy] = []
    for strategy in active:
        name = strategy.spec.name
        if strategy.spec.created_by != "agent":
            runnable.append(strategy)
        elif config.mode != "paper":
            write(f"Skipped strategy {name}: created by the agent, runs on paper only")
        elif state_db is None or not reviewed(state_db, strategy):
            write(f"Skipped strategy {name}: not reviewed in this exact version;"
                  f" run `taos skill activate {name}`")  # fmt: skip
        else:
            runnable.append(strategy)
    return tuple(runnable)


def _serve_gateway(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    write: Callable[[str], None],
    *,
    client: httpx.Client | None,
    model: ModelClient | None = None,
    web: WebChannel | None = None,
) -> AgentDesk | None:
    """Gateway Telegram (F4-3) bila ada operator di allowlist. Tanpa token atau jaringan:
    peringatan saja; trading tidak pernah bergantung pada gateway. Mengembalikan desk agent
    (untuk dibangunkan mode monitor), atau None. Dengan `web` (U3) desk yang SAMA juga melayani
    chat web, juga bila Telegram tidak dipakai."""
    telegram = config.gateway.telegram
    if not telegram.allowed_user_ids:
        return _web_only_desk(paths, config, runtime, stack, web, model)
    try:
        token = load_secrets(paths.env).get("TELEGRAM_BOT_TOKEN")
    except (SecretsError, KeyError):
        write(f"Telegram gateway off: TELEGRAM_BOT_TOKEN missing in {paths.env}")
        return _web_only_desk(paths, config, runtime, stack, web, model)
    adapter = TelegramAdapter(token, base_url=telegram.base_url, client=client)
    stack.callback(adapter.close)
    if web is not None:
        web.attach_telegram(adapter)
    desk = _agent_desk(paths, config, runtime, web or adapter, model)
    if desk is not None:
        desk.start()
        stack.callback(desk.stop)
    control = DaemonControl(runtime, actor="operator:telegram")
    router = CommandRouter(
        control, paths, allowed_user_ids=telegram.allowed_user_ids, desk=desk, reply=adapter.send
    )
    # Kursor notifier dibuat sebelum gateway mulai polling: /kill pertama tidak boleh dianggap
    # riwayat lama (start pertama mulai dari baris terakhir journal).
    _serve_notifier(paths, config, runtime, stack, send=adapter.send, write=write)
    service = GatewayService(adapter, router, poll_interval_s=telegram.poll_interval_s)
    service.start()
    stack.callback(service.stop)  # LIFO: loop berhenti dulu, lalu desk, lalu klien HTTP
    chat = "free chat on" if desk is not None else "free chat off (no LLM key)"
    write(f"Telegram gateway on ({len(telegram.allowed_user_ids)} operator(s), {chat})")
    return desk


def _web_only_desk(  # noqa: PLR0913, PLR0917 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    web: WebChannel | None,
    model: ModelClient | None,
) -> AgentDesk | None:
    if web is None:
        return None
    desk = _agent_desk(paths, config, runtime, web, model)
    if desk is not None:
        desk.start()
        stack.callback(desk.stop)
    return desk


def _serve_notifier(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    *,
    send: Callable[[int, str], object],
    write: Callable[[str], None],
) -> None:
    """Notifikasi FR-GW-05 (F4-4): thread notifier + outbox, terpisah dari jalur trading.

    Gagal menyiapkan notifikasi tidak boleh menghentikan daemon trading (review #81, M3).
    """
    telegram = config.gateway.telegram
    if telegram.notify_level == "none":
        return
    notifier: Notifier | None = None
    try:
        notifier = notifier_for(paths, config, runtime)
        outbox = Outbox(paths.state_db, send, header=f"TAOS · {paths.name} · {config.mode}")
    except Exception as exc:
        if notifier is not None:
            notifier.close()
        _log.exception("notifications could not start")
        write(f"Telegram notifications off: {type(exc).__name__} (see logs)")
        return
    outbox.start()
    stack.callback(outbox.stop)
    notifier.start()
    stack.callback(notifier.close)  # LIFO: notifier berhenti dulu, lalu outbox


def notifier_for(paths: ProfilePaths, config: TaosConfig, runtime: TradingRuntime) -> Notifier:
    """Notifier daemon: journal, kesehatan venue, budget, dan harga basi (FR-MD-03)."""
    return Notifier(
        paths,
        config,
        venues=(runtime.venue.name,),
        budget=lambda: budget_exhausted(runtime.oms, config),
        feed_stale=runtime.feed.stale_symbols,
    )


def _agent_desk(
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    adapter: MessageChannel,
    model: ModelClient | None,
) -> AgentDesk | None:
    if model is None:
        try:
            model = LlmClient.from_config(config, load_secrets(paths.env))
        except (SecretsError, KeyError, ValueError) as exc:
            _log.info("gateway free chat off: %s", type(exc).__name__)
            return None
    factory = build_agent_factory(runtime, config, model)
    reviewer = _reviewer(paths, config, runtime, model)
    # Giliran dari webhook (B54): agent hanya-baca terpisah, tidak pernah toolset trade.
    restricted = build_agent_factory(runtime, config, model, toolsets=restricted_toolsets(config))
    # Review M2: chat web memakai toolset sendiri (tanpa trade/delegate/skill secara bawaan).
    factory_for = (
        web_factory_for(runtime, config, model) if isinstance(adapter, WebChannel) else None
    )
    desk = AgentDesk(
        factory, adapter.send, runtime=runtime, config=config,
        after_turn=reviewer.on_turn if reviewer is not None else None,
        restricted_factory=restricted,
        placeholder=adapter,  # "Thinking..." diedit menjadi jawaban (FR-GW-01)
        factory_for=factory_for,
    )  # fmt: skip
    if isinstance(adapter, WebChannel):
        adapter.session_of = desk.session_of
    return desk


def _reviewer(
    paths: ProfilePaths, config: TaosConfig, runtime: TradingRuntime, model: ModelClient
) -> BackgroundReviewer | None:
    if config.memory.review_every <= 0:
        return None
    telegram = config.gateway.telegram
    recipients = telegram.allowed_user_ids if telegram.notify_level == "all" else ()

    def notify(text: str) -> None:
        if recipients:
            queue_texts(paths.state_db, recipients, [text])

    venue = runtime.venue.name
    trading = TradingContext(oms=runtime.oms, market=runtime.market, venue=venue,
                             symbols=tuple(config.risk.allowlist.get(venue, ())))  # fmt: skip
    return BackgroundReviewer(paths=paths, config=config, trading=trading, model=model,
                              notify=notify)  # fmt: skip


def _serve_rpc(
    paths: ProfilePaths, runtime: TradingRuntime, stack: ExitStack, write: Callable[[str], None]
) -> None:
    """RPC lokal (F4-1). Gagal dibuka -> peringatan saja: kill/panic tetap bekerja lewat DB."""
    # U3 (B60): profil yang diprovisikan untuk user dashboard -> berkas bacaannya 0640.
    if share_profile(paths):
        _log.info("profile files shared read-only with the dashboard group")
    server = RpcServer(socket_path(paths), daemon_handlers(runtime))
    try:
        server.start()
    except (RpcUnavailableError, OSError) as exc:
        _log.warning("rpc unavailable: %s", exc)
        write(f"RPC disabled ({exc}); taos kill/panic still work through the journal.")
        return
    stack.callback(server.stop)  # LIFO: berhenti sebelum runtime ditutup


def serve_ui_rpc(  # noqa: PLR0913, PLR0917 - titik perakitan proses
    paths: ProfilePaths,
    runtime: TradingRuntime,
    stack: ExitStack,
    write: Callable[[str], None],
    actions: Mapping[str, Callable[[dict[str, object]], object]] | None = None,
    info: Callable[[], dict[str, object]] | None = None,
) -> RpcServer | None:
    """Socket kedua untuk dashboard (U3, B60): allowlist sendiri, slot sendiri, grup `taos-ui`
    (0660) hanya bila profil diprovisikan. Gagal dibuka = dashboard hanya-baca, trading jalan."""
    mode = 0o660 if is_shared(paths.root) else 0o600
    server = RpcServer(
        ui_socket_path(paths), ui_handlers(DaemonControl(runtime), actions, info),
        mode=mode, max_connections=UI_MAX_CONNECTIONS,
        allowed_uids=ui_allowed_uids(dashboard_user(DASHBOARD_USER)),
    )  # fmt: skip
    try:
        server.start()
    except (RpcUnavailableError, OSError) as exc:
        _log.warning("ui rpc unavailable: %s", exc)
        write(f"Dashboard socket disabled ({exc}); the web dashboard stays read-only.")
        return None
    stack.callback(server.stop)
    return server


def _runtime(
    paths: ProfilePaths,
    config: TaosConfig,
    *,
    source: MarketDataSource | None,
    client_factory: ClientFactory,
    write: Callable[[str], None],
) -> TradingRuntime:
    if config.mode == "paper":
        return build_paper_runtime(paths.name, source=source, config=config)
    runtime, note = build_live_runtime(
        paths.name, config=config, client_factory=client_factory, source=source
    )
    label = (
        "SHADOW (orders are never sent)" if config.mode == "shadow" else "LIVE MICRO (real orders)"
    )
    write(f"{label} · {runtime.venue.name} · {note}")
    write(_clock_check_line(runtime))
    return runtime


def _clock_check_line(runtime: TradingRuntime) -> str:
    """PRD 8.3 butir 5: operator harus tahu apakah pergeseran jam benar-benar diperiksa."""
    check = runtime.clock_check
    if not isinstance(check, ClockDriftMonitor):
        return f"Clock drift vs {runtime.venue.name}: not checked (venue has no server time)"
    limit = int(check.max_drift.total_seconds())
    every = CLOCK_CHECK_INTERVAL_S
    return (
        f"Clock drift vs {runtime.venue.name}: checked every {every}s, kill switch above {limit}s"
    )


def _trading_context(runtime: TradingRuntime, config: TaosConfig) -> TradingContext:
    venue = runtime.venue.name
    return TradingContext(
        oms=runtime.oms,
        market=runtime.market,
        venue=venue,
        symbols=tuple(config.risk.allowlist.get(venue, ())),
    )


def _agents(  # noqa: PLR0913 - perakitan sesi LLM opsional
    paths: ProfilePaths,
    config: TaosConfig,
    stack: ExitStack,
    *,
    trading: TradingContext,
    active: tuple[Strategy, ...],
    model: ModelClient | None,
) -> StrategyAgents | None:
    if all(s.spec.decision_mode == "script" for s in active):
        return None
    if model is None:
        try:
            model = LlmClient.from_config(config, load_secrets(paths.env))
        except SecretsError as exc:
            raise RunError(f"{exc}. LLM strategies need the provider key in {paths.env}.") from None
    store = SessionStore.open(paths.state_db)
    stack.callback(store.close)
    return StrategyAgents(paths.name, config, store, model, trading, prompt_index(active))


def _summary(report: LoadReport, active: tuple[Strategy, ...]) -> str:
    if not active:
        total = len(report.strategies)
        return (
            f"No active strategies ({total} loaded). Set 'status: active' in a SKILL.md under "
            "the profile's skills/ folder. Feeds, guardian and kill switch keep running."
        )
    return "Active strategies: " + prompt_index(active)


def _loop(
    runner: StrategyRunner,
    stop: threading.Event,
    interval: float,
    clock: Callable[[], datetime],
    write: Callable[[str], None],
) -> None:
    while not stop.is_set():
        try:
            results = runner.tick(clock())
        except Exception:
            # Loop strategi tidak boleh mati diam-diam; stop guardian dan kill switch berjalan
            # di thread lain dan tidak bergantung pada loop ini (review #84, H1).
            _log.exception("strategy tick failed")
            results = []
        for result in results:
            _report(result, write)
        stop.wait(interval)


def _report(result: StepResult, write: Callable[[str], None]) -> None:
    line = f"{result.strategy} {result.symbol}: {result.status} {result.detail}".rstrip()
    _log.info(line)
    if result.status not in _QUIET:
        write(line)


@contextmanager
def _stop_on_signals(stop: threading.Event) -> Generator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield  # sinyal hanya bisa dipasang di thread utama (test menjalankan run di thread lain)
        return

    def handler(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    previous = {s: signal.signal(s, handler) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)
