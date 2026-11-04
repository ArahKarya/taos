"""Rekonsiliasi OMS dengan venue (FR-OMS-03, S6).

1. Order SUBMITTING (status tidak pasti setelah crash/timeout) dicek ke venue lewat client_order_id:
   ada -> diadopsi; tidak ada -> EXPIRED. Tidak pernah dikirim ulang secara buta.
2. Fill disinkronkan.
3. Saldo base asset di venue dibandingkan dengan posisi tercatat. Selisih di bawah minimum venue
   adalah dust; selisih lain membuat venue tidak sehat (R5 menolak order pembuka).
"""

import logging
from decimal import Decimal
from typing import Literal

from taos.domain.rounding import floor_to_step
from taos.domain.types import MarketRules
from taos.oms.oms import Oms

_log = logging.getLogger("taos.oms")
ReconcileStatus = Literal["ok", "dust_only", "mismatch", "error"]


def reconcile(oms: Oms) -> ReconcileStatus:
    venue = oms.venue
    try:
        _resolve_submitting(oms)
        oms.sync()
        diffs, dust = _compare(oms)
    except Exception as exc:
        _log.exception("reconciliation failed")
        oms.journal.record_reconciliation(venue.name, "error", [{"error": type(exc).__name__}], [])
        return "error"
    status: ReconcileStatus = "mismatch" if diffs else ("dust_only" if dust else "ok")
    oms.journal.record_reconciliation(venue.name, status, diffs, dust)
    if status == "mismatch":
        _log.error("reconciliation mismatch on %s: %s", venue.name, diffs)
    return status


def _resolve_submitting(oms: Oms) -> None:
    for record in oms.journal.orders_with_status("SUBMITTING"):
        if record.venue != oms.venue.name:
            continue
        found = oms.venue.get_order(record.client_order_id)
        with oms.journal.transaction() as conn:
            if found is None:
                oms.journal.transition(
                    conn, record.id, "EXPIRED", {"reconcile": "not found at venue; not resent"}
                )
            else:
                oms.journal.transition(conn, record.id, "SUBMITTED", {"reconcile": "adopted"})


def _compare(oms: Oms) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    balances = oms.venue.balances()
    diffs: list[dict[str, str]] = []
    dust: list[dict[str, str]] = []
    for symbol in oms.builder.symbols():
        rules = oms.venue.market_rules(symbol)
        position = oms.journal.position(oms.venue.name, symbol)
        recorded = position.qty if position else Decimal(0)
        balance = balances.get(rules.base)
        held = balance.total if balance else Decimal(0)
        delta = held - recorded
        if delta == 0:
            continue
        row = {"symbol": symbol, "venue_qty": str(held), "recorded_qty": str(recorded)}
        (dust if _is_dust(abs(delta), rules, oms, symbol) else diffs).append(row)
    return diffs, dust


def _is_dust(delta: Decimal, rules: MarketRules, oms: Oms, symbol: str) -> bool:
    quote = oms.builder.market_quote(symbol)
    price = quote.mid if quote else Decimal(0)
    tradable = floor_to_step(delta, rules.lot_size)
    return tradable < rules.min_qty or delta * price < rules.min_notional
