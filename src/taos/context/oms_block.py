"""Blok status trading yang dibangkitkan kode dari OMS (FR-CORE-08).

Blok ini tidak pernah diringkas LLM: angka posisi, order aktif, dan PnL disalin apa adanya ke
hasil kompresi, supaya agent tidak bekerja dengan qty/harga yang "diingat" salah.
"""

from datetime import datetime
from decimal import Decimal

from taos.oms.oms import Oms


def oms_block(oms: Oms, now: datetime) -> str:
    with oms.lock:
        journal = oms.journal
        positions = [p for p in journal.positions() if p.qty != 0]
        orders = journal.active_orders()
        row = journal.connection.execute(
            "SELECT equity, realized FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
        ).fetchone()
    lines = [f"Live trading state from the OMS at {now.isoformat(timespec='seconds')}:"]
    lines.append("Open positions:" if positions else "Open positions: none")
    for p in positions:
        stop = _plain(p.stop_price) if p.stop_price is not None else "none"
        entry = _plain(p.avg_entry)
        lines.append(
            f"- {p.venue} {p.symbol} {p.side} qty {_plain(p.qty)} entry {entry} stop {stop}"
            f" ({p.stop_mode or '-'})"
        )
    lines.append("Active orders:" if orders else "Active orders: none")
    for o in orders:
        price = o.limit_price or o.trigger_price
        at = f" @ {_plain(price)}" if price is not None else ""
        lines.append(
            f"- {o.client_order_id} {o.symbol} {o.side} {o.type} {o.role} {o.status}"
            f" remaining {_plain(o.remaining)}{at}"
        )
    if row:
        lines.append(f"Latest PnL snapshot: equity {row[0]}, realized {row[1]}")
    return "\n".join(lines)


def _plain(value: object) -> str:
    return format(value.normalize(), "f") if isinstance(value, Decimal) else str(value)
