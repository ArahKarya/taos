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
    # Lock profil: guardian dan submit tidak boleh berjalan di tengah rekonsiliasi.
    with oms.lock:
        return _reconcile(oms)


def _reconcile(oms: Oms) -> ReconcileStatus:
    venue = oms.venue
    try:
        _resolve_submitting(oms)
        oms.sync()
        _ensure_baseline(oms)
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
    oms.resolve_uncertain(oms.venue.name)


def _ensure_baseline(oms: Oms) -> None:
    """Keputusan B22: saldo akun live sebelum TAOS dicatat sekali sebagai milik operator.

    Hanya untuk journal yang belum pernah men-trade di venue ini; jika sudah ada riwayat tanpa
    baseline, selisihnya dilaporkan sebagai mismatch sampai operator menerimanya.
    """
    name = oms.venue.name
    if oms.builder.venue_kind != "ccxt" or oms.journal.external_balances(name) is not None:
        return
    if oms.journal.has_trading_history(name):
        return
    held = {asset: b.total for asset, b in oms.venue.balances().items()}
    # Modal TAOS (equity_allocation, dalam mata uang dasar) BUKAN milik operator.
    quote, allocation = oms.builder.allocation
    available = held.get(quote, Decimal(0))
    if available < allocation:
        _log.warning("%s holds %s %s, less than equity_allocation %s", name, available, quote,
                     allocation)  # fmt: skip
    held[quote] = max(available - allocation, Decimal(0))
    oms.journal.set_external_balances(
        name, held, note=f"first start; TAOS keeps {allocation} {quote}"
    )
    _log.info("recorded %d existing assets on %s as operator-owned", len(held), name)


def _compare(oms: Oms) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    balances = oms.venue.balances()
    external = oms.journal.external_balances(oms.venue.name) or {}
    diffs: list[dict[str, str]] = []
    dust: list[dict[str, str]] = []
    for symbol in oms.builder.symbols():
        rules = oms.venue.market_rules(symbol)
        position = oms.journal.position(oms.venue.name, symbol)
        # Dust yang dicatat OMS sendiri memang tertinggal di venue.
        recorded = (position.qty if position else Decimal(0)) + oms.journal.dust_qty(
            oms.venue.name, symbol
        )
        balance = balances.get(rules.base)
        # Saldo milik operator (baseline B22) tidak pernah dianggap posisi TAOS.
        held = (balance.total if balance else Decimal(0)) - external.get(rules.base, Decimal(0))
        delta = held - recorded
        if delta == 0:
            continue
        row = {"symbol": symbol, "venue_qty": str(held), "recorded_qty": str(recorded)}
        (dust if _is_dust(abs(delta), rules, oms, symbol) else diffs).append(row)
    return diffs, dust


def _is_dust(delta: Decimal, rules: MarketRules, oms: Oms, symbol: str) -> bool:
    quote = oms.builder.market_quote(symbol)
    if quote is None:
        return False  # tanpa harga, selisih tidak bisa dinilai kecil: anggap mismatch
    price = quote.mid
    tradable = floor_to_step(delta, rules.lot_size)
    return tradable < rules.min_qty or delta * price < rules.min_notional
