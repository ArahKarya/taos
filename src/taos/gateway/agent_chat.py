"""Chat bebas ke agent lewat gateway (F4-3, FR-GW-03 teks bebas).

- Satu sesi agent per chat; `/new` memulai sesi baru.
- Giliran agent berjalan di SATU thread worker dengan antrian kecil: polling gateway dan
  `/kill` tidak pernah menunggu agent (FR-GW-04). `/kill` dan `/panic` menginterupsi giliran
  yang sedang berjalan.
- Toolset dari `gateway.telegram.toolsets` (default hanya baca); `trade` opt-in, dan usulan
  order tetap lewat Risk Engine -> OMS (aturan #2).
- Budget LLM harian diperiksa sebelum giliran diterima (NFR-11).
- Dengan `placeholder` (adapter yang punya `edit_message`, FR-GW-01), desk sendiri mengirim
  "Thinking..." lalu mengeditnya menjadi jawaban akhir: satu pesan, bukan dua. Edit atau kirim
  placeholder gagal -> perilaku lama (jawaban dikirim sebagai pesan baru).
- Giliran *terbatas* (webhook, B54): jalur sendiri berprioritas rendah (satu slot), agent baru per
  giliran dengan toolset hanya-baca (`RESTRICTED_TOOLSETS`, tanpa trade/memori/skill/delegasi),
  tidak pernah berbagi sesi dengan chat operator dan tanpa review memori latar belakang. Ditolak
  bila antrian operator berisi pekerjaan; budget LLM diperiksa lagi saat giliran mulai.
"""

import logging
import queue
import threading
from collections.abc import Callable
from datetime import UTC, datetime

from taos.agents.wiring import build_delegator
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.context.wiring import build_compressor
from taos.core.loop import Agent, AgentSettings
from taos.core.session_store import SessionStore
from taos.cost_tracking import CostRecordingModel
from taos.gateway.base import IncomingMessage, MessageChannel
from taos.llm.types import ModelClient
from taos.llm_budget import budget_reason
from taos.memory.wiring import candle_history, session_memory
from taos.oms.costs import LlmCostLedger
from taos.prompt.builder import build_system_prompt, inputs_from_config
from taos.runtime import TradingRuntime
from taos.tools.builtin.delegate_tools import register_delegate_tools
from taos.tools.builtin.memory_tools import register_memory_tools
from taos.tools.builtin.skill_tools import register_skill_tools
from taos.tools.builtin.trading import register_trading_tools, unread_order_checker
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry

_log = logging.getLogger("taos.gateway")
AgentFactory = Callable[[SessionStore], Agent]
AGENT_BUSY = "agent busy"
THINKING = "Thinking..."
BUSY_REPLY = "Busy: the agent is still working on earlier messages. Try again shortly."
# Nilai kembali diabaikan: adapter mengembalikan SendResult, outbox/tiruan mengembalikan None.
Send = Callable[[int, str], object]
RESTRICTED_UNAVAILABLE = "restricted agent not configured"
# Satu-satunya toolset yang boleh dipakai giliran yang dipicu dari luar (webhook): hanya baca.
RESTRICTED_TOOLSETS: frozenset[str] = frozenset({"market", "account", "journal"})
_IDLE_WAIT_S = 0.25


def restricted_toolsets(config: TaosConfig) -> tuple[str, ...]:
    """Toolset gateway operator dikurangi semua yang bisa menulis atau mendelegasikan."""
    return tuple(t for t in config.gateway.telegram.toolsets if t in RESTRICTED_TOOLSETS)


def build_agent_factory(
    runtime: TradingRuntime,
    config: TaosConfig,
    model: ModelClient,
    *,
    toolsets: tuple[str, ...] | None = None,
) -> AgentFactory:
    toolsets = tuple(config.gateway.telegram.toolsets) if toolsets is None else toolsets
    venue = runtime.venue.name
    trading = TradingContext(
        oms=runtime.oms,
        market=runtime.market,
        venue=venue,
        symbols=tuple(config.risk.allowlist.get(venue, ())),
    )

    def make(store: SessionStore) -> Agent:
        registry = ToolRegistry()
        register_trading_tools(registry, trading)
        register_memory_tools(registry, runtime.paths.state_db)
        register_skill_tools(registry, runtime.paths.skills)
        view = registry.view(tuple(t for t in toolsets if t != "delegate"))
        memory = session_memory(runtime.paths, trading.symbols, toolsets,
                                history=candle_history(runtime.market))  # fmt: skip
        inputs = inputs_from_config(
            runtime.paths.name, config, toolsets=toolsets, started_on=datetime.now(UTC).date(),
            memory=memory.snapshot,
        )  # fmt: skip
        prompt = build_system_prompt(inputs)
        record = store.create_session(
            profile=runtime.paths.name,
            model=config.llm.model,
            system_prompt=prompt.text,
            toolsets=toolsets,
        )
        if "delegate" in toolsets:
            # Registry baru: delegate butuh id sesi parent untuk mencatat biaya child.
            delegator = build_delegator(
                paths=runtime.paths, config=config, secrets=_secrets(runtime.paths),
                trading=trading, model=model, parent_session_id=record.id,
                on_brief=memory.manager.on_delegation,
            )  # fmt: skip
            register_delegate_tools(registry, delegator)
            view = registry.view(toolsets)
        # Biaya chat masuk llm_costs: sumber R17 dan budget harian.
        recording = CostRecordingModel(model, LlmCostLedger.for_oms(runtime.oms), record.id)
        return Agent(
            session=record,
            prompt=prompt,
            store=store,
            model=recording,
            dispatcher=Dispatcher(view),
            tools=view.specs(),
            settings=AgentSettings(
                max_iterations=config.agent.max_iterations,
                max_output_tokens=config.agent.max_output_tokens,
            ),
            stop_checkers=(unread_order_checker,) if "trade" in toolsets else (),
            context=memory.context,
            compressor=build_compressor(
                config, _compress_model(model, runtime, record.id), runtime.oms,
                pre_compress=memory.manager.on_pre_compress,
            ),
            hooks=memory.manager,
        )  # fmt: skip

    return make


def _compress_model(model: ModelClient, runtime: TradingRuntime, session_id: str) -> ModelClient:
    # Ringkasan kompresi juga biaya LLM sesi ini (R17, FR-EVAL-03).
    return CostRecordingModel(model, LlmCostLedger.for_oms(runtime.oms), session_id,
                              task="compress")  # fmt: skip


def _secrets(paths: ProfilePaths) -> Secrets | None:
    """Child riset butuh kunci sumber riset; tanpa .env yang terbaca, riset tidak tersedia."""
    try:
        return load_secrets(paths.env)
    except SecretsError:
        return None


class AgentDesk:
    def __init__(  # noqa: PLR0913 - keyword-only kecuali factory/send
        self,
        factory: AgentFactory,
        send: Send,
        *,
        runtime: TradingRuntime,
        config: TaosConfig,
        max_queue: int = 3,
        after_turn: Callable[[], object] | None = None,
        placeholder: MessageChannel | None = None,
        restricted_factory: AgentFactory | None = None,
        factory_for: Callable[[int], AgentFactory | None] | None = None,
    ) -> None:
        self._factory = factory
        # U3 review M2: chat tertentu (web) memakai factory dengan toolset sendiri.
        self._factory_for = factory_for
        self._restricted_factory = restricted_factory
        # Jalur webhook terpisah, satu slot: tidak pernah mengambil tempat pesan operator.
        self._restricted: queue.Queue[tuple[int, str]] = queue.Queue(maxsize=1)
        self._after_turn = after_turn  # review latar belakang (FR-MEM-04)
        self._send = send
        self._placeholder = placeholder
        self._runtime = runtime
        self._config = config
        # (chat, teks, id pesan placeholder yang akan diedit atau None)
        self._queue: queue.Queue[tuple[int, str, int | None]] = queue.Queue(maxsize=max_queue)
        self._agents: dict[int, Agent] = {}
        self._resets: set[int] = set()
        self._current: Agent | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- dipanggil dari thread gateway -----------------------------------------------------

    def submit(self, message: IncomingMessage) -> str | None:
        """Balasan untuk router, atau None bila placeholder sudah dikirim desk sendiri."""
        reason = budget_reason(self._runtime.oms, self._config)
        if reason:
            return f"Not now: {reason}."
        if self._queue.full():
            return BUSY_REPLY
        placeholder_id = self._send_placeholder(message.chat_id)
        try:
            # Placeholder dikirim SEBELUM masuk antrian: worker tidak pernah mengedit pesan yang
            # belum ada.
            self._queue.put_nowait((message.chat_id, message.text, placeholder_id))
        except queue.Full:  # wake() dari thread lain mengisi slot terakhir
            if placeholder_id is None:
                return BUSY_REPLY
            self._deliver(message.chat_id, BUSY_REPLY, placeholder_id)
            return None
        return None if placeholder_id is not None else THINKING

    def _send_placeholder(self, chat: int) -> int | None:
        if self._placeholder is None:
            return None
        try:
            return self._placeholder.send(chat, THINKING).message_id
        except Exception as exc:
            _log.warning("gateway placeholder failed: %s", type(exc).__name__)
            return None

    def wake(self, chat: int, prompt: str) -> str | None:
        """Giliran agent yang dipicu sistem (mode monitor, FR-SCH-03); balasan ke `chat`.
        Mengembalikan alasan bila agent tidak dibangunkan (budget habis / antrian penuh)."""
        reason = budget_reason(self._runtime.oms, self._config)
        if reason:
            return reason
        try:
            self._queue.put_nowait((chat, prompt, None))
        except queue.Full:
            return AGENT_BUSY
        return None

    def wake_restricted(self, chat: int, prompt: str) -> str | None:
        """Giliran hanya-baca untuk pemicu dari luar (webhook, B54). Alasan bila tidak dibangunkan:
        tanpa agent terbatas (fail-closed, tidak pernah jatuh ke agent penuh), budget habis, atau
        sibuk (operator punya pekerjaan di antrian, atau slot webhook terisi)."""
        if self._restricted_factory is None:
            return RESTRICTED_UNAVAILABLE
        reason = budget_reason(self._runtime.oms, self._config)
        if reason:
            return reason
        if not self._queue.empty():
            return AGENT_BUSY
        try:
            self._restricted.put_nowait((chat, prompt))
        except queue.Full:
            return AGENT_BUSY
        return None

    def interrupt(self, reason: str) -> None:
        with self._lock:
            if self._current is not None:
                self._current.interrupt.set(reason)

    def reset(self, chat: int) -> None:
        with self._lock:
            self._resets.add(chat)

    def session_of(self, chat: int) -> str | None:
        with self._lock:
            agent = self._agents.get(chat)
            return None if agent is None or chat in self._resets else agent.session_id

    # --- worker ----------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-agent-desk", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.interrupt("shutdown")
        if self._thread is not None:
            self._thread.join(15)
            self._thread = None

    def _run(self) -> None:
        # SessionStore (SQLite) dibuka di thread yang memakainya.
        store = SessionStore.open(self._runtime.paths.state_db)
        try:
            while not self._stop.is_set():
                self._step(store)
        finally:
            with self._lock:
                for agent in self._agents.values():
                    agent.end_session()  # + hook memori on_session_end (FR-MEM-02)
                self._agents.clear()
            store.close()

    def _step(self, store: SessionStore) -> None:
        """Satu giliran: pesan operator/monitor selalu didahulukan dari webhook."""
        try:
            chat, text, placeholder_id = self._queue.get_nowait()
        except queue.Empty:
            pass
        else:
            self._turn(store, chat, text, placeholder_id)
            return
        try:
            chat, text = self._restricted.get_nowait()
        except queue.Empty:
            pass
        else:
            self._restricted_turn(store, chat, text)
            return
        try:
            chat, text, placeholder_id = self._queue.get(timeout=_IDLE_WAIT_S)
        except queue.Empty:
            return
        self._turn(store, chat, text, placeholder_id)

    def _restricted_turn(self, store: SessionStore, chat: int, text: str) -> None:
        factory = self._restricted_factory
        # Budget diperiksa lagi saat giliran benar-benar mulai (bisa habis selama menunggu).
        reason = budget_reason(self._runtime.oms, self._config)
        if factory is None or reason:
            _log.warning("webhook wake-up dropped at start: %s", reason or RESTRICTED_UNAVAILABLE)
            return
        agent: Agent | None = None
        try:
            agent = factory(store)
            with self._lock:
                self._current = agent
            result = agent.run_turn(text)
            reply = result.text or f"({result.status}) {result.error or 'no answer'}"
        except Exception:
            _log.exception("restricted agent turn failed")
            reply = "The agent failed on an automatic wake-up; see the daemon log."
        finally:
            with self._lock:
                self._current = None
            if agent is not None:
                agent.end_session()  # sesi sekali pakai: teks dari luar tidak terbawa
        self._deliver(chat, reply, None)

    def _turn(self, store: SessionStore, chat: int, text: str, placeholder_id: int | None) -> None:
        try:
            agent = self._agent_for(store, chat)
            agent.interrupt.clear()
            with self._lock:
                self._current = agent
            result = agent.run_turn(text)
            reply = result.text or f"({result.status}) {result.error or 'no answer'}"
            if self._after_turn is not None:
                self._after_turn()
        except Exception:
            _log.exception("gateway agent turn failed")
            reply = "The agent failed on this message; see the daemon log."
        finally:
            with self._lock:
                self._current = None
        self._deliver(chat, reply, placeholder_id)

    def _deliver(self, chat: int, reply: str, placeholder_id: int | None) -> None:
        """Edit placeholder bila ada; edit gagal -> kirim sebagai pesan baru (perilaku lama)."""
        if placeholder_id is not None and self._placeholder is not None:
            try:
                self._placeholder.edit_message(chat, placeholder_id, reply)
                return
            except Exception as exc:
                _log.warning("gateway edit failed (%s); sending a new message", type(exc).__name__)
        try:
            self._send(chat, reply)
        except Exception:
            _log.exception("sending the agent reply failed")

    def _agent_for(self, store: SessionStore, chat: int) -> Agent:
        with self._lock:
            if chat in self._resets:
                self._resets.discard(chat)
                old = self._agents.pop(chat, None)
                if old is not None:
                    old.end_session()  # `/new`: + hook memori on_session_end
            agent = self._agents.get(chat)
        if agent is None:
            special = self._factory_for(chat) if self._factory_for is not None else None
            agent = (special or self._factory)(store)
            with self._lock:
                self._agents[chat] = agent
        return agent
