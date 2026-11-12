"""Perakitan `Delegator` untuk sesi parent (chat CLI dan Telegram) dan papan pipeline."""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from taos.agents.delegate import BriefObserver, DelegationLimits, Delegator, Registrar
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets
from taos.cost_tracking import CostRecordingModel
from taos.llm.types import ModelClient
from taos.llm_budget import budget_reason
from taos.oms.costs import LlmCostLedger
from taos.oms.journal import OmsJournal
from taos.research.service import build_service
from taos.tools.builtin.market import register_market_tools
from taos.tools.builtin.market_context import MarketScope
from taos.tools.builtin.research import register_research_tools
from taos.tools.builtin.trading_context import TradingContext

_log = logging.getLogger("taos.agents")
Sensitive = Callable[[], tuple[str, ...]]


def sensitive_values(trading: TradingContext) -> Sensitive:
    """Qty posisi dan order terbuka: tidak boleh muncul di kueri riset child (pelajaran #52)."""
    return journal_sensitive(trading.oms.journal, trading.oms.lock)


def journal_sensitive(journal: OmsJournal, lock: threading.RLock) -> Sensitive:
    """Seperti `sensitive_values`, dibaca dari journal mana pun (papan memakai koneksi sendiri)."""

    def values() -> tuple[str, ...]:
        with lock:
            positions = [p for p in journal.positions() if p.qty != 0]
            orders = journal.active_orders()
        quantities = [abs(p.qty) for p in positions] + [o.remaining for o in orders]
        return tuple(format(q.normalize(), "f") for q in quantities if q > 0)

    return values


@dataclass(frozen=True)
class DelegatorParts:
    """Yang dibutuhkan Delegator selain model: pasar baca-saja, ledger biaya, budget, rahasia
    yang harus disaring dari kueri riset. Tidak memuat OMS (papan shadow/live, B57)."""

    market: MarketScope
    symbols: tuple[str, ...]
    ledger: LlmCostLedger
    budget: Callable[[], str | None]
    sensitive: Sensitive


def build_delegator(  # noqa: PLR0913 - perakitan, keyword-only
    *,
    paths: ProfilePaths,
    config: TaosConfig,
    secrets: Secrets | None,
    trading: TradingContext,
    model: ModelClient,
    parent_session_id: str,
    limits: DelegationLimits | None = None,
    on_brief: BriefObserver | None = None,
) -> Delegator:
    parts = DelegatorParts(
        market=trading, symbols=trading.symbols, ledger=LlmCostLedger.for_oms(trading.oms),
        budget=lambda: budget_reason(trading.oms, config), sensitive=sensitive_values(trading),
    )  # fmt: skip
    return assemble_delegator(paths=paths, config=config, secrets=secrets, parts=parts,
                              model=model, parent_session_id=parent_session_id, limits=limits,
                              on_brief=on_brief)  # fmt: skip


def assemble_delegator(  # noqa: PLR0913 - perakitan, keyword-only
    *,
    paths: ProfilePaths,
    config: TaosConfig,
    secrets: Secrets | None,
    parts: DelegatorParts,
    model: ModelClient,
    parent_session_id: str,
    limits: DelegationLimits | None = None,
    on_brief: BriefObserver | None = None,
) -> Delegator:
    market = parts.market
    registrars: dict[str, Registrar] = {"market": lambda r: register_market_tools(r, market)}
    if secrets is not None:
        service = build_service(paths, config, secrets, sensitive=parts.sensitive)
        registrars["research"] = lambda r: register_research_tools(r, service)
    ledger = parts.ledger

    def wrap(inner: ModelClient, _child_session: str) -> ModelClient:
        # Biaya child dicatat ke sesi parent (FR-EVAL-03): budget harian tetap satu.
        return CostRecordingModel(inner, ledger, parent_session_id, task="delegate")

    return Delegator(
        state_db=paths.state_db,
        profile=paths.name,
        model_name=config.llm.model,
        model=model,
        registrars=registrars,
        symbols=parts.symbols,
        wrap_model=wrap,
        limits=limits,
        budget=parts.budget,
        on_brief=on_brief,
    )
