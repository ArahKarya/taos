"""`taos chat`: REPL in-process untuk satu sesi agent (F1; daemon + RPC menyusul di F4).

Toolset `delegate` (FR-SUB-01) dirakit sama seperti chat Telegram (`build_delegator`): batas
Delegator yang sama, role yang sama, child tanpa trade/memory/delegate. Ia butuh runtime paper
(toolset `market` child dan pencatatan biaya ke sesi parent), jadi ikut menyalakan runtime.
"""

import logging
import signal
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

from taos.agents.wiring import build_delegator
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.context.wiring import build_compressor
from taos.core.loop import Agent, AgentSettings
from taos.core.phases import TurnResult
from taos.core.session_store import SessionNotFoundError, SessionRecord, SessionStore
from taos.cost_tracking import CostRecordingModel
from taos.llm.client import LlmClient
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import ModelClient
from taos.marketdata.source import MarketDataSource
from taos.memory.wiring import SessionMemory, candle_history, session_memory
from taos.obs.logging import configure_logging, session_context, shutdown_logging
from taos.oms.costs import LlmCostLedger
from taos.prompt.builder import SystemPrompt, build_system_prompt, inputs_from_config
from taos.research.service import build_service
from taos.runtime import RuntimeConfigError, build_paper_runtime, profile_lock
from taos.tools.builtin.debug import register_debug_tools
from taos.tools.builtin.delegate_tools import TOOLSET as DELEGATE_TOOLSET
from taos.tools.builtin.delegate_tools import register_delegate_tools
from taos.tools.builtin.memory_tools import register_memory_tools
from taos.tools.builtin.research import TOOLSET as RESEARCH_TOOLSET
from taos.tools.builtin.research import register_research_tools
from taos.tools.builtin.skill_tools import register_skill_tools
from taos.tools.builtin.trading import (
    TRADING_TOOLSETS,
    register_trading_tools,
    unread_order_checker,
)
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import RegistryError, ToolRegistry, ToolView

_log = logging.getLogger("taos.chat")
# Toolset yang butuh runtime trading paper (lock profil, OMS, market).
RUNTIME_TOOLSETS = (*TRADING_TOOLSETS, DELEGATE_TOOLSET)
EXIT_COMMANDS = frozenset({"/exit", "/quit"})
PROMPT_MARK = "> "


class ChatError(Exception):
    """Kegagalan startup yang dilaporkan ke operator dengan exit code 1."""


@dataclass(frozen=True)
class ChatOptions:
    profile: str
    resume: str | None = None
    toolsets: tuple[str, ...] | None = None
    provider_script: Path | None = None


@dataclass(frozen=True)
class _Setup:
    paths: ProfilePaths
    config: TaosConfig
    secrets: Secrets


def run_chat(  # noqa: PLR0913 - semua opsi injeksi bersifat keyword-only
    options: ChatOptions,
    *,
    model: ModelClient | None = None,
    read_line: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
    on_agent: Callable[[Agent], None] | None = None,
    market_source: MarketDataSource | None = None,
) -> int:
    try:
        setup = _load_profile(options.profile)
        client = model or _model_client(options, setup)
    except ChatError as exc:
        write(f"Error: {exc}")
        return 1
    configure_logging(setup.paths.logs)
    store = SessionStore.open(setup.paths.state_db)
    try:
        with ExitStack() as stack:
            record, trading = _open_with_runtime(
                options, setup, store, write, stack=stack, source=market_source
            )
            agent = _start_session(record, setup, store, client, write=write, trading=trading)
            if on_agent is not None:
                on_agent(agent)
            _repl(agent, read_line, write)
        _finish(store, agent, write)
        return 0
    except ChatError as exc:
        write(f"Error: {exc}")
        return 1
    finally:
        store.close()
        shutdown_logging()


# --- startup -------------------------------------------------------------------------------


def _load_profile(name: str) -> _Setup:
    try:
        paths = profile_paths(name)
    except ProfileError as exc:
        raise ChatError(str(exc)) from None
    if not paths.config.exists():
        raise ChatError(f"profile '{name}' not found; create it with: taos init {name}")
    try:
        return _Setup(paths, load_config(paths.config), load_secrets(paths.env))
    except (ConfigError, SecretsError) as exc:
        raise ChatError(f"{exc}\nRun: taos doctor --profile {name}") from None


def _model_client(options: ChatOptions, setup: _Setup) -> ModelClient:
    if options.provider_script is not None:
        return ScriptedModelClient.from_file(options.provider_script)
    try:
        return LlmClient.from_config(setup.config, setup.secrets)
    except SecretsError as exc:
        raise ChatError(f"{exc}. Fill it in {setup.paths.env} (permissions stay 600).") from None


def _start_session(  # noqa: PLR0913 - titik perakitan sesi
    record: SessionRecord,
    setup: _Setup,
    store: SessionStore,
    model: ModelClient,
    *,
    write: Callable[[str], None],
    trading: TradingContext | None,
) -> Agent:
    # Prompt sesi diambil dari DB, bukan dirakit ulang: byte-identik walau config sudah berubah.
    prompt = SystemPrompt.of(record.system_prompt)
    history = candle_history(trading.market) if trading is not None else None
    memory = session_memory(setup.paths, _symbols(setup), record.toolsets, history=history)
    view = _tool_view(record.toolsets, setup, trading, parent=(record.id, model, memory))
    write(
        f"TAOS chat · session {record.id} · profile {setup.paths.name} · "
        f"mode {setup.config.mode} · model {record.model}\n"
        "Type /exit or press Ctrl-D to end. Ctrl-C stops the current turn."
    )
    compress_model = model
    if trading is not None:
        # Sesi yang bisa men-trade: biayanya masuk llm_costs, sumber R17 (anggaran LLM harian).
        ledger = LlmCostLedger.for_oms(trading.oms, clock=trading.clock)
        compress_model = CostRecordingModel(model, ledger, record.id, task="compress")
        model = CostRecordingModel(model, ledger, record.id)
    compressor = build_compressor(setup.config, compress_model, trading.oms if trading else None,
                                  pre_compress=memory.manager.on_pre_compress)  # fmt: skip
    return Agent(
        session=record,
        prompt=prompt,
        store=store,
        model=model,
        dispatcher=Dispatcher(view),
        tools=view.specs(),
        settings=AgentSettings(
            max_iterations=setup.config.agent.max_iterations,
            max_output_tokens=setup.config.agent.max_output_tokens,
        ),
        stop_checkers=(unread_order_checker,) if trading is not None else (),
        context=memory.context,
        compressor=compressor,
        hooks=memory.manager,
    )


def _symbols(setup: _Setup) -> tuple[str, ...]:
    """Simbol allowlist semua venue: memori trade dicari untuk simbol yang disebut operator."""
    return tuple(sorted({s for symbols in setup.config.risk.allowlist.values() for s in symbols}))


def _open_with_runtime(  # noqa: PLR0913 - titik perakitan sesi
    options: ChatOptions,
    setup: _Setup,
    store: SessionStore,
    write: Callable[[str], None],
    *,
    stack: ExitStack,
    source: MarketDataSource | None,
) -> tuple[SessionRecord, TradingContext | None]:
    """Sesi baru: runtime trading dinyalakan (atau ditolak) sebelum sesi ditulis ke DB, agar
    penolakan (mode live, profil sibuk) tidak meninggalkan sesi yatim."""
    if options.resume is None:
        toolsets = options.toolsets or setup.config.agent.toolsets
        trading = stack.enter_context(_trading_runtime(setup, toolsets, source))
        return _open_record(options, setup, store, write), trading
    record = _open_record(options, setup, store, write)
    return record, stack.enter_context(_trading_runtime(setup, record.toolsets, source))


def _open_record(
    options: ChatOptions, setup: _Setup, store: SessionStore, write: Callable[[str], None]
) -> SessionRecord:
    if options.resume is not None:
        try:
            loaded = store.resume_session(options.resume)
        except SessionNotFoundError as exc:
            raise ChatError(str(exc)) from None
        if loaded.recovered_tool_calls:
            write(f"Recovered interrupted tool calls: {', '.join(loaded.recovered_tool_calls)}")
        return loaded.record
    toolsets = options.toolsets or setup.config.agent.toolsets
    _validate_toolsets(toolsets, setup)  # validasi toolset sebelum sesi dibuat
    inputs = inputs_from_config(
        setup.paths.name, setup.config, toolsets=toolsets, started_on=datetime.now(UTC).date(),
        memory=session_memory(setup.paths, (), toolsets).snapshot,
    )  # fmt: skip
    prompt = build_system_prompt(inputs)
    return store.create_session(
        profile=setup.paths.name,
        model=setup.config.llm.model,
        system_prompt=prompt.text,
        toolsets=toolsets,
    )


# (id sesi parent, model mentah, memori sesi): untuk mendaftarkan `delegate`.
_Parent = tuple[str, ModelClient, SessionMemory]


def _tool_view(
    toolsets: tuple[str, ...],
    setup: _Setup,
    trading: TradingContext | None,
    *,
    parent: _Parent | None = None,
) -> ToolView:
    _check_combination(toolsets)
    registry = ToolRegistry()
    register_debug_tools(registry)
    register_memory_tools(registry, setup.paths.state_db)
    register_skill_tools(registry, setup.paths.skills)
    if trading is not None:
        register_trading_tools(registry, trading)
        if DELEGATE_TOOLSET in toolsets and parent is not None:
            _register_delegate(registry, setup, trading, parent)
    if RESEARCH_TOOLSET in toolsets:
        sensitive = _sensitive(trading) if trading is not None else _no_sensitive
        service = build_service(setup.paths, setup.config, setup.secrets, sensitive=sensitive)
        register_research_tools(registry, service)
    try:
        return registry.view(toolsets, available_secrets=setup.secrets.available())
    except RegistryError as exc:
        raise ChatError(str(exc)) from None


def _register_delegate(
    registry: ToolRegistry, setup: _Setup, trading: TradingContext, parent: _Parent
) -> None:
    """Sama dengan chat Telegram: biaya child dicatat ke sesi parent, brief ke hook memori."""
    session_id, model, memory = parent
    delegator = build_delegator(
        paths=setup.paths, config=setup.config, secrets=setup.secrets, trading=trading,
        model=model, parent_session_id=session_id, on_brief=memory.manager.on_delegation,
    )  # fmt: skip
    register_delegate_tools(registry, delegator)


# memory: catatan/profil operator bisa memuat detail trade dan preferensi (review #96, M1).
_PRIVATE_TOOLSETS = frozenset({"trade", "account", "journal", "memory", "skill"})


def _check_combination(toolsets: tuple[str, ...]) -> None:
    # Hasil riset tidak tepercaya (NFR-10): agent yang membacanya tidak memegang tool eksekusi
    # order di sesi yang sama (docs/06 Risiko 3, #24).
    # Juga account/journal: saldo dan riwayat trade bisa dibocorkan model yang terkena injeksi
    # lewat URL riset (review keamanan #52). Riset hanya bersama toolset data publik.
    private = sorted(set(toolsets) & _PRIVATE_TOOLSETS)
    if RESEARCH_TOOLSET in toolsets and private:
        raise ChatError(
            f"toolset 'research' cannot be combined with {', '.join(private)} in one session;"
            " research in one session (with market/debug), then trade in another"
        )


def _no_sensitive() -> tuple[str, ...]:
    return ()


def _sensitive(trading: TradingContext) -> Callable[[], tuple[str, ...]]:
    """Qty posisi dan order terbuka: tidak boleh muncul di kueri riset (bocor ke pihak ketiga)."""

    def values() -> tuple[str, ...]:
        oms = trading.oms
        with oms.lock:
            positions = [p for p in oms.journal.positions() if p.qty != 0]
            orders = oms.journal.active_orders()
        quantities = [abs(p.qty) for p in positions] + [o.remaining for o in orders]
        return tuple(format(q.normalize(), "f") for q in quantities if q > 0)

    return values


def _validate_toolsets(toolsets: tuple[str, ...], setup: _Setup) -> None:
    # Toolset trading baru bisa dirakit setelah runtime menyala; di sini cukup dikenali namanya.
    _check_combination(toolsets)
    _tool_view(tuple(t for t in toolsets if t not in RUNTIME_TOOLSETS), setup, None)


@contextmanager
def _trading_runtime(
    setup: _Setup, toolsets: tuple[str, ...], source: MarketDataSource | None
) -> Generator[TradingContext | None]:
    """Sesi dengan toolset trading memiliki profil: lock, runtime paper, guardian, monitor."""
    if not set(toolsets) & set(RUNTIME_TOOLSETS):
        yield None
        return
    if setup.config.mode != "paper":
        raise ChatError("trading tools in chat run on paper only until live venues ship (F3)")
    with ExitStack() as stack:
        try:
            stack.enter_context(profile_lock(setup.paths))
            runtime = build_paper_runtime(setup.paths.name, source=source, config=setup.config)
        except RuntimeConfigError as exc:
            raise ChatError(str(exc)) from None
        stack.callback(runtime.close)
        runtime.start()
        venue = runtime.venue.name
        yield TradingContext(
            oms=runtime.oms,
            market=runtime.market,
            venue=venue,
            symbols=tuple(setup.config.risk.allowlist.get(venue, ())),
        )


# --- REPL ----------------------------------------------------------------------------------


def _repl(agent: Agent, read_line: Callable[[str], str], write: Callable[[str], None]) -> None:
    while True:
        try:
            line = read_line(PROMPT_MARK).strip()
        except (EOFError, KeyboardInterrupt, StopIteration):
            write("")
            return
        if not line:
            continue
        if line in EXIT_COMMANDS:
            return
        agent.interrupt.clear()
        with session_context(agent.session_id), _interrupt_on_sigint(agent):
            _log.info("turn started")
            result = agent.run_turn(line)
            _log.info("turn finished: %s (%d iterations)", result.status, result.iterations)
        _show(result, write)


def _show(result: TurnResult, write: Callable[[str], None]) -> None:
    for tool in result.tool_results:
        write(f"  ⚙ {tool.name}: {'ok' if tool.ok else tool.status}")
    if result.text:
        write(result.text)
    if result.status != "completed":
        detail = f": {result.error}" if result.error else ""
        write(f"[turn {result.status}{detail}]")


def _finish(store: SessionStore, agent: Agent, write: Callable[[str], None]) -> None:
    agent.end_session()  # + hook memori on_session_end (FR-MEM-02)
    record = store.get_session(agent.session_id)
    write(
        f"Session {agent.session_id} ended · tokens {record.input_tokens} in / "
        f"{record.output_tokens} out · cost ${record.cost_usd}"
    )


@contextmanager
def _interrupt_on_sigint(agent: Agent) -> Generator[None]:
    """Selama giliran berjalan, Ctrl-C menghentikan giliran, bukan proses."""

    def handler(_signum: int, _frame: FrameType | None) -> None:
        agent.interrupt.set("operator pressed Ctrl-C")

    try:
        previous = signal.signal(signal.SIGINT, handler)
    except ValueError:  # bukan thread utama (mis. di dalam test runner)
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
