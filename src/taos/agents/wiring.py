"""Perakitan `Delegator` untuk sesi parent (chat CLI dan Telegram)."""

import logging
from collections.abc import Callable

from taos.agents.delegate import BriefObserver, DelegationLimits, Delegator, Registrar
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets
from taos.cost_tracking import CostRecordingModel
from taos.llm.types import ModelClient
from taos.llm_budget import budget_reason
from taos.oms.costs import LlmCostLedger
from taos.research.service import build_service
from taos.tools.builtin.market import register_market_tools
from taos.tools.builtin.research import register_research_tools
from taos.tools.builtin.trading_context import TradingContext

_log = logging.getLogger("taos.agents")


def sensitive_values(trading: TradingContext) -> Callable[[], tuple[str, ...]]:
    """Qty posisi dan order terbuka: tidak boleh muncul di kueri riset child (pelajaran #52)."""

    def values() -> tuple[str, ...]:
        oms = trading.oms
        with oms.lock:
            positions = [p for p in oms.journal.positions() if p.qty != 0]
            orders = oms.journal.active_orders()
        quantities = [abs(p.qty) for p in positions] + [o.remaining for o in orders]
        return tuple(format(q.normalize(), "f") for q in quantities if q > 0)

    return values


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
    registrars: dict[str, Registrar] = {"market": lambda r: register_market_tools(r, trading)}
    if secrets is not None:
        service = build_service(paths, config, secrets, sensitive=sensitive_values(trading))
        registrars["research"] = lambda r: register_research_tools(r, service)
    ledger = LlmCostLedger.for_oms(trading.oms)

    def wrap(inner: ModelClient, _child_session: str) -> ModelClient:
        # Biaya child dicatat ke sesi parent (FR-EVAL-03): budget harian tetap satu.
        return CostRecordingModel(inner, ledger, parent_session_id, task="delegate")

    return Delegator(
        state_db=paths.state_db,
        profile=paths.name,
        model_name=config.llm.model,
        model=model,
        registrars=registrars,
        symbols=trading.symbols,
        wrap_model=wrap,
        limits=limits,
        budget=lambda: budget_reason(trading.oms, config),
        on_brief=on_brief,
    )
