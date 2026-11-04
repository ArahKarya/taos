"""Matematika posisi spot dari fill (FR-OMS-04). Murni dan Decimal.

Beli: fee dalam base asset mengurangi qty yang diterima (`net_qty`), harga rata-rata memakai biaya
quote yang benar-benar dibayar. Jual: rugi/laba terealisasi = (harga - rata-rata) x qty - fee quote.
Sisa di bawah `min_notional` atau lot menjadi dust (dicatat terpisah, tidak dianggap posisi).
"""

from dataclasses import dataclass, replace
from decimal import Decimal

from taos.domain.rounding import floor_to_step
from taos.domain.types import Fill, MarketRules, Position

_ZERO = Decimal(0)


@dataclass(frozen=True)
class PositionUpdate:
    position: Position
    realized_delta: Decimal
    net_qty: Decimal
    dust_qty: Decimal


def apply_fill(
    position: Position | None, fill: Fill, rules: MarketRules, *, venue: str
) -> PositionUpdate:
    current = position or Position(venue, fill.symbol, _ZERO, _ZERO)
    if fill.side == "buy":
        return _buy(current, fill, rules)
    return _sell(current, fill, rules)


def _buy(position: Position, fill: Fill, rules: MarketRules) -> PositionUpdate:
    fee_in_base = fill.fee if fill.fee_asset == rules.base else _ZERO
    net = fill.qty - fee_in_base
    cost = fill.qty * fill.price
    new_qty = position.qty + net
    average = (position.qty * position.avg_entry + cost) / new_qty if new_qty > 0 else _ZERO
    updated = replace(position, qty=new_qty, avg_entry=average)
    return PositionUpdate(updated, _ZERO, net, _ZERO)


def _sell(position: Position, fill: Fill, rules: MarketRules) -> PositionUpdate:
    fee_in_quote = fill.fee if fill.fee_asset == rules.quote else fill.fee * fill.price
    realized = (fill.price - position.avg_entry) * fill.qty - fee_in_quote
    remaining = position.qty - fill.qty
    dust = _ZERO
    if remaining > 0 and _is_dust(remaining, fill.price, rules):
        dust, remaining = remaining, _ZERO
    updated = replace(
        position,
        qty=remaining,
        avg_entry=position.avg_entry if remaining > 0 else _ZERO,
        realized_pnl=position.realized_pnl + realized,
        stop_price=position.stop_price if remaining > 0 else None,
        stop_mode=position.stop_mode if remaining > 0 else None,
    )
    return PositionUpdate(updated, realized, fill.qty, dust)


def _is_dust(qty: Decimal, price: Decimal, rules: MarketRules) -> bool:
    return floor_to_step(qty, rules.lot_size) < rules.min_qty or qty * price < rules.min_notional


def closable_qty(position: Position, free_base: Decimal, rules: MarketRules) -> Decimal:
    """Qty yang bisa ditutup: floor_to_lot(min(posisi tercatat, saldo bebas venue)) (FR-TOOL-06)."""
    return floor_to_step(min(abs(position.qty), free_base), rules.lot_size)
