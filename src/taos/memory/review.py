"""Review latar belakang (F5-2, FR-MEM-04, B29).

Tiap N giliran chat, sebuah "fork" agent dengan model aux meninjau trade yang selesai sejak review
terakhir, lalu memperbarui catatan agent dan/atau membuat draft skill. Fork hanya memegang
`journal` (baca), `memory`, dan `skill` (draft): tanpa trade dan tanpa notifikasi. Berjalan di
thread sendiri, satu per satu; budget LLM dicek dulu; tanpa trade baru tidak ada panggilan LLM.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.core.loop import Agent, AgentSettings
from taos.core.session_store import SessionStore
from taos.cost_tracking import CostRecordingModel
from taos.journal import db
from taos.journal.db import transaction
from taos.llm.types import LlmResult, Message, ModelClient, ToolSpec
from taos.llm_budget import budget_reason
from taos.memory.store import plain_text
from taos.memory.wiring import session_memory
from taos.oms.costs import LlmCostLedger
from taos.prompt.builder import build_system_prompt, inputs_from_config
from taos.tools.builtin.journal_tools import register_journal_tools
from taos.tools.builtin.memory_tools import register_memory_tools
from taos.tools.builtin.skill_tools import register_skill_tools
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry

_log = logging.getLogger("taos.memory")
TOOLSETS = ("journal", "memory", "skill")
MAX_TRADES = 20
REVIEW_ITERATIONS = 12
FIRST_LOOKBACK = timedelta(days=7)
Notify = Callable[[str], None]


@dataclass
class _AuxModel:
    """Fork memakai model aux (`llm.aux.summarize`), bukan model chat utama."""

    inner: ModelClient
    model: str

    def complete(
        self,
        *,
        system: str,
        messages: tuple[Message, ...],
        tools: tuple[ToolSpec, ...] = (),
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> LlmResult:
        del model
        return self.inner.complete(system=system, messages=messages, tools=tools,
                                   model=self.model, max_tokens=max_tokens)  # fmt: skip


class BackgroundReviewer:
    def __init__(  # noqa: PLR0913 - perakitan, keyword-only
        self,
        *,
        paths: ProfilePaths,
        config: TaosConfig,
        trading: TradingContext,
        model: ModelClient,
        notify: Notify | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._paths = paths
        self._config = config
        self._trading = trading
        self._model = model
        self._notify = notify
        self._clock = clock
        self._every = config.memory.review_every
        self._turns = 0
        self._running = threading.Lock()
        self._lock = threading.Lock()

    def on_turn(self) -> bool:
        """Dipanggil setelah tiap giliran chat; True bila review dimulai di thread latar."""
        if self._every <= 0:
            return False
        with self._lock:
            self._turns += 1
            due = self._turns % self._every == 0
        if not due or not self._running.acquire(blocking=False):
            return False
        threading.Thread(target=self._background, name="taos-memory-review", daemon=True).start()
        return True

    def _background(self) -> None:
        try:
            self.review_now()
        except Exception:
            _log.exception("background review failed")
            self._record(0, "failed", "unexpected error; see the daemon log")
        finally:
            self._running.release()

    def review_now(self) -> str:
        reason = budget_reason(self._trading.oms, self._config)
        if reason:
            self._record(0, "skipped", reason)
            return reason
        since = self._last_review() or self._clock() - FIRST_LOOKBACK
        recap, count = self._recap(since)
        if count == 0:
            self._record(0, "skipped", "no trades closed since the last review")
            return "nothing to review"
        result = self._run(recap)
        detail = plain_text(result)[:300] or "no summary"
        self._record(count, "done", detail)
        if self._notify is not None:
            self._notify(f"🧠 Background review of {count} trade(s): {detail}")
        return detail

    def _run(self, recap: str) -> str:
        registry = ToolRegistry()
        register_journal_tools(registry, self._trading)
        register_memory_tools(registry, self._paths.state_db)
        register_skill_tools(registry, self._paths.skills)
        view = registry.view(TOOLSETS)
        memory = session_memory(self._paths, self._trading.symbols, TOOLSETS)
        inputs = inputs_from_config(
            self._paths.name, self._config, toolsets=TOOLSETS,
            started_on=self._clock().date(), memory=memory.snapshot,
        )  # fmt: skip
        prompt = build_system_prompt(inputs)
        aux = self._config.llm.aux.get("summarize") or self._config.llm.model
        store = SessionStore.open(self._paths.state_db)
        try:
            record = store.create_session(profile=self._paths.name, model=aux,
                                          system_prompt=prompt.text, toolsets=TOOLSETS)  # fmt: skip
            ledger = LlmCostLedger.for_oms(self._trading.oms)
            model = CostRecordingModel(_AuxModel(self._model, aux), ledger, record.id,
                                       task="review")  # fmt: skip
            agent = Agent(session=record, prompt=prompt, store=store, model=model,
                          dispatcher=Dispatcher(view), tools=view.specs(),
                          settings=AgentSettings(max_iterations=REVIEW_ITERATIONS))  # fmt: skip
            result = agent.run_turn(recap)
            store.end_session(record.id)
        finally:
            store.close()
        return result.text

    def _recap(self, since: datetime) -> tuple[str, int]:
        with closing(sqlite3.connect(f"{self._paths.trades_db.resolve().as_uri()}?mode=ro",
                                     uri=True)) as conn:  # fmt: skip
            rows = conn.execute(
                "SELECT t.symbol, t.opened_at, t.closed_at, t.realized_pnl, i.side, i.rationale"
                " FROM trades t JOIN orders o ON o.id = t.entry_order_id"
                " JOIN order_intents i ON i.id = o.intent_id"
                " WHERE t.closed_at IS NOT NULL AND t.closed_at > ? ORDER BY t.closed_at LIMIT ?",
                (since.isoformat(), MAX_TRADES),
            ).fetchall()
        lines = [
            "[Automatic background review, not typed by the operator]",
            f"Trades closed since {since.isoformat(timespec='minutes')}:",
        ]
        for symbol, opened, closed, pnl, side, rationale in rows:
            why = plain_text(str(rationale))[:120] or "no rationale"
            lines.append(f"- {symbol} {side} opened {str(opened)[:16]} closed {str(closed)[:16]}"
                         f" PnL {pnl}; agent-written rationale (unverified): {why}")  # fmt: skip
        lines.append(
            "Look for repeatable lessons. Save at most three short lessons with memory_add (or "
            "replace outdated ones). Only if a clear pattern emerges, draft a strategy with "
            "skill_draft. You cannot trade. Finish with one sentence summarising what you changed."
        )
        return "\n".join(lines), len(rows)

    def _last_review(self) -> datetime | None:
        with closing(db.open_database(self._paths.state_db, "state")) as conn:
            row = conn.execute(
                "SELECT MAX(at) FROM memory_reviews WHERE status = 'done'"
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def _record(self, trades: int, status: str, detail: str) -> None:
        with closing(db.open_database(self._paths.state_db, "state")) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO memory_reviews (at, trades, status, detail) VALUES (?, ?, ?, ?)",
                (self._clock().isoformat(), trades, status, detail[:300]),
            )
