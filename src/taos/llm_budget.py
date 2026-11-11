"""Budget LLM harian (NFR-11), diperiksa sebelum agent dibangunkan (strategi dan gateway)."""

import logging
import sqlite3
import threading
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
    reason = budget_exhausted(oms, config, clock)
    if reason is not None:
        _log.error("%s; agent not woken", reason)
    return reason


def budget_exhausted(
    oms: Oms, config: TaosConfig, clock: Callable[[], datetime] | None = None
) -> str | None:
    """Seperti `budget_reason` tanpa log: dipakai notifier yang memeriksa tiap menit (#70)."""
    spent, budget = llm_spend(oms.journal.connection, oms.lock, config, clock)
    if spent < budget:
        return None
    return f"LLM budget for today is used up ({spent} of {budget} USD)"


def llm_spend(
    connection: sqlite3.Connection,
    lock: threading.RLock,
    config: TaosConfig,
    clock: Callable[[], datetime] | None = None,
) -> tuple[Decimal, Decimal]:
    """(terpakai hari ini, budget harian) dari trades.db mana pun — juga koneksi papan sendiri
    di shadow/live (B57), sehingga papan dan agent menghitung satu budget yang sama."""
    if clock is None:
        ledger = LlmCostLedger(connection, lock=lock)
    else:
        ledger = LlmCostLedger(connection, lock=lock, clock=clock)
    spent, _unpriced = ledger.today()
    budget = RiskLimits.from_config(config).llm_budget(
        config.mode, _equity(connection, lock, config)
    )
    return spent, budget


def _equity(connection: sqlite3.Connection, lock: threading.RLock, config: TaosConfig) -> Decimal:
    """Ekuitas terakhir dari pencatat PnL (murah, tanpa jaringan); awal: alokasi profil."""
    with lock:
        row = connection.execute(
            "SELECT equity FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
        ).fetchone()
    return from_db(row[0]) if row else config.equity_allocation
