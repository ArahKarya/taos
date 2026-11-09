"""Sesi agent untuk strategi mode LLM: review kandidat (`llm_filter`) dan keputusan penuh
(`llm_full`). Setiap kandidat = satu sesi baru dengan prompt beku dan toolset sempit.

Fail-closed: reviewer yang tidak memanggil `review_candidate` dianggap menolak.

Budget LLM harian (NFR-11) diperiksa SEBELUM agent dibangunkan: bila biaya hari ini sudah
mencapai budget, review menolak dan keputusan penuh dilewati tanpa memanggil model. Posisi yang
terbuka tetap dilindungi stop dan guardian, yang tidak memakai LLM.
"""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal

from taos.config.schema import TaosConfig
from taos.core.loop import Agent, AgentSettings
from taos.core.session_store import SessionStore
from taos.core.stop_gate import StopChecker
from taos.cost_tracking import CostRecordingModel
from taos.journal.decimal_codec import from_db
from taos.llm.types import ModelClient
from taos.oms.costs import LlmCostLedger
from taos.prompt.builder import build_system_prompt, inputs_from_config
from taos.risk.snapshot import RiskLimits
from taos.skills.library import SignalOutcome
from taos.skills.loader import Strategy
from taos.skills.runner import Candidate, Review
from taos.tools.builtin.market import register_market_tools
from taos.tools.builtin.review import ReviewBox, register_review_tool
from taos.tools.builtin.trading import (
    TRADING_TOOLSETS,
    register_trading_tools,
    unread_order_checker,
)
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry

_log = logging.getLogger("taos.strategy")
REVIEW_TOOLSETS = ("review", "market")


@dataclass(frozen=True)
class StrategyAgents:
    profile: str
    config: TaosConfig
    store: SessionStore
    model: ModelClient
    trading: TradingContext
    strategies_index: str

    def review(self, candidate: Candidate) -> Review:
        over = self._over_budget()
        if over:
            return Review("reject", reason=over)
        box = ReviewBox()
        registry = ToolRegistry()
        register_review_tool(registry, box)
        register_market_tools(registry, self.trading)
        owner = (candidate.strategy_id or None, candidate.signal_id or None)
        agent = self._agent(REVIEW_TOOLSETS, registry, (), owner=owner)
        try:
            result = agent.run_turn(_candidate_text(candidate))
            _log.info("review of %s: %s", candidate.signal_id, result.status)
        finally:
            self.store.end_session(agent.session_id)
        return box.decision or Review("reject", reason="reviewer gave no decision")

    def decide(
        self, strategy: Strategy, symbol: str, outcome: SignalOutcome, signal_id: str
    ) -> str:
        over = self._over_budget()
        if over:
            return f"skipped: {over}"
        spec = strategy.spec
        oms = self.trading.oms
        with oms.lock:  # koneksi journal dibagi dengan thread guardian
            strategy_id = oms.journal.ensure_strategy(
                spec.name, spec.version, created_by=spec.created_by
            )
        # Agent hanya melihat simbol strategi ini, bukan seluruh allowlist (review silang #48).
        symbols = tuple(s for s in spec.symbols if s in self.trading.symbols)
        context = replace(
            self.trading, strategy_id=strategy_id, signal_id=signal_id, symbols=symbols
        )
        registry = ToolRegistry()
        register_trading_tools(registry, context)
        agent = self._agent(
            TRADING_TOOLSETS, registry, (unread_order_checker,), owner=(strategy_id, signal_id)
        )
        try:
            result = agent.run_turn(_decision_text(strategy, symbol, outcome))
        finally:
            self.store.end_session(agent.session_id)
        return f"{result.status}: {result.text[:200]}"

    def _over_budget(self) -> str | None:
        """Alasan menolak membangunkan agent, atau None bila budget hari ini masih tersisa."""
        oms = self.trading.oms
        spent, _unpriced = LlmCostLedger.for_oms(oms, clock=self.trading.clock).today()
        budget = RiskLimits.from_config(self.config).llm_budget(self.config.mode, self._equity())
        if spent < budget:
            return None
        reason = f"LLM budget for today is used up ({spent} of {budget} USD)"
        _log.error("%s; agent not woken", reason)  # F4-4 meneruskan ini ke Telegram
        return reason

    def _equity(self) -> Decimal:
        """Ekuitas terakhir dari pencatat PnL (murah, tanpa jaringan); awal: alokasi profil."""
        oms = self.trading.oms
        with oms.lock:
            row = oms.journal.connection.execute(
                "SELECT equity FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        return from_db(row[0]) if row else self.config.equity_allocation

    def _agent(
        self,
        toolsets: tuple[str, ...],
        registry: ToolRegistry,
        checkers: tuple[StopChecker, ...],
        *,
        owner: tuple[str | None, str | None],
    ) -> Agent:
        inputs = inputs_from_config(
            self.profile,
            self.config,
            toolsets=toolsets,
            started_on=datetime.now(UTC).date(),
            strategies=self.strategies_index,
        )
        prompt = build_system_prompt(inputs)
        record = self.store.create_session(
            profile=self.profile,
            model=self.config.llm.model,
            system_prompt=prompt.text,
            toolsets=toolsets,
        )
        view = registry.view(toolsets)
        agent_config = self.config.agent
        # Setiap panggilan model dicatat ke llm_costs dengan strategi dan sinyalnya (FR-EVAL-03).
        model = CostRecordingModel(
            self.model,
            LlmCostLedger.for_oms(self.trading.oms, clock=self.trading.clock),
            record.id,
            strategy_id=owner[0],
            signal_id=owner[1],
        )
        return Agent(
            session=record,
            prompt=prompt,
            store=self.store,
            model=model,
            dispatcher=Dispatcher(view),
            tools=view.specs(),
            settings=AgentSettings(
                max_iterations=agent_config.max_iterations,
                max_output_tokens=agent_config.max_output_tokens,
            ),
            stop_checkers=checkers,
        )


def _candidate_text(candidate: Candidate) -> str:
    return (
        f"Strategy {candidate.strategy} proposes a long on {candidate.symbol}.\n"
        f"- Entry (ask): {candidate.entry}\n- Stop: {candidate.stop}\n- Size: {candidate.qty}\n"
        f"- Signal: {candidate.rationale}\n\n"
        "Check the market if useful, then call review_candidate exactly once. Approve, reject, "
        "shrink with factor, or tighten the stop. Without a decision the trade is rejected."
    )


def _decision_text(strategy: Strategy, symbol: str, outcome: SignalOutcome) -> str:
    return (
        f"Strategy {strategy.spec.name} signals {outcome.direction} on {symbol}: "
        f"{outcome.rationale}.\n\nPlaybook:\n{strategy.playbook}\n\n"
        "Decide using the tools. If you trade, use propose_order with a stop_loss; the Risk "
        "Engine has the final say. If you do not trade, say why."
    )
