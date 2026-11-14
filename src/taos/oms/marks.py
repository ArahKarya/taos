"""Tanda Monitor Live dari OMS: keputusan Risk Engine dan pengiriman order ke venue.

Hanya kode (cek yang gagal, status order), simbol, sisi, peran, dan qty; alasan teks dan
rationale tidak pernah. Perekam aktivitas aman-gagal: tanda yang gagal dicatat tidak pernah
mengubah keputusan atau order (`taos.obs.activity`).
"""

from collections.abc import Callable

from taos.domain.types import OrderIntent, OrderRole, OrderStatus
from taos.obs import activity
from taos.risk.engine import RiskDecision


def decision(intent: OrderIntent, found: RiskDecision, role: OrderRole) -> None:
    activity.point("risk", found.failed_check or "approved",
                   "approved" if found.approved else "rejected", symbol=intent.symbol,
                   side=intent.side, role=role, qty=intent.qty, venue=intent.venue)  # fmt: skip


def sent(intent: OrderIntent, role: OrderRole, send: Callable[[], OrderStatus]) -> OrderStatus:
    """Span `order` di sekitar `Oms._send` (yang sendiri tidak pernah melempar)."""
    span = activity.start("order", role, symbol=intent.symbol, side=intent.side, qty=intent.qty,
                          venue=intent.venue)  # fmt: skip
    try:
        status = send()
    except BaseException:
        # Review L: span tidak boleh tertinggal "berjalan" bila `_send` melempar (mis. DB).
        activity.end(span, "error")
        raise
    activity.end(span, status)
    return status
