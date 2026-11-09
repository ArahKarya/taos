"""Budget LLM harian (NFR-11), diperiksa sebelum agent dibangunkan (strategi dan gateway)."""

import logging
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal

from taos.config.schema import TaosConfig
from taos.journal.decimal_codec import from_db
from taos.oms.costs import LlmCostLedger
from taos.oms.oms import Oms
from taos.risk.snapshot import RiskLimits

_log = logging.getLogger("taos.llm")


def budget_reason(
    oms: Oms, config: TaosConfig, clock: Callable[[], datetime] | None = None
) -> str | None:
    """Alasan menolak membangunkan agent, atau None bila budget hari ini masih tersisa."""
    ledger = (
        LlmCostLedger.for_oms(oms) if clock is None else LlmCostLedger.for_oms(oms, clock=clock)
    )
    spent, _unpriced = ledger.today()
    budget = RiskLimits.from_config(config).llm_budget(config.mode, _equity(oms, config))
    if spent < budget:
        return None
    reason = f"LLM budget for today is used up ({spent} of {budget} USD)"
    _log.error("%s; agent not woken", reason)  # F4-4 meneruskan ini ke Telegram
    return reason


def _equity(oms: Oms, config: TaosConfig) -> Decimal:
    """Ekuitas terakhir dari pencatat PnL (murah, tanpa jaringan); awal: alokasi profil."""
    with oms.lock:
        row = oms.journal.connection.execute(
            "SELECT equity FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
        ).fetchone()
    return from_db(row[0]) if row else config.equity_allocation
