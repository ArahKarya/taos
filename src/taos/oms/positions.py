"""Matematika posisi spot dari fill (FR-OMS-04). Murni dan Decimal.

Beli: fee dalam base asset mengurangi qty yang diterima (`net_qty`), harga rata-rata memakai biaya
quote yang benar-benar dibayar. Jual: rugi/laba terealisasi = (harga - rata-rata) x qty - fee quote.
Sisa di bawah `min_notional` atau lot menjadi dust (dicatat terpisah, tidak dianggap posisi).
"""

import logging
from dataclasses import dataclass, replace
from decimal import Decimal

from taos.domain.rounding import floor_to_step
from taos.domain.types import Fill, MarketRules, Position

_ZERO = Decimal(0)
_log = logging.getLogger("taos.oms")


@dataclass(frozen=True)
class PositionUpdate:
    position: Position
    realized_delta: Decimal
    net_qty: Decimal
    dust_qty: Decimal
    dust_cost: Decimal = _ZERO  # biaya perolehan dust (qty x harga rata-rata saat terbentuk)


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
    # Fee dalam quote ikut menjadi biaya masuk; fee aset lain (mis. BNB) tidak bisa dinilai di sini.
    fee_in_quote = fill.fee if fill.fee_asset == rules.quote else _ZERO
    cost = fill.qty * fill.price + fee_in_quote
    new_qty = position.qty + net
    average = (position.qty * position.avg_entry + cost) / new_qty if new_qty > 0 else _ZERO
    updated = replace(position, qty=new_qty, avg_entry=average)
    return PositionUpdate(updated, _ZERO, net, _ZERO)


def _sell(position: Position, fill: Fill, rules: MarketRules) -> PositionUpdate:
    if fill.fee_asset == rules.quote:
        fee_in_quote = fill.fee
    elif fill.fee_asset == rules.base:
        fee_in_quote = fill.fee * fill.price
    else:
        _log.warning(
            "fee in %s cannot be valued for %s; PnL excludes it", fill.fee_asset, fill.symbol
        )
        fee_in_quote = _ZERO
    sold = min(fill.qty, max(position.qty, _ZERO))
    if fill.qty > sold:
        # Jual melebihi posisi tercatat: jangan membuat posisi spot negatif; rekonsiliasi menandai.
        _log.error("sell fill %s exceeds recorded position %s", fill.qty, position.qty)
    realized = (fill.price - position.avg_entry) * sold - fee_in_quote
    remaining = position.qty - sold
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
        # Posisi flat tidak punya pemilik; pembuka berikutnya menjadi pemiliknya (review #48).
        strategy_id=position.strategy_id if remaining > 0 else None,
    )
    return PositionUpdate(updated, realized, fill.qty, dust, dust * position.avg_entry)


def _is_dust(qty: Decimal, price: Decimal, rules: MarketRules) -> bool:
    return floor_to_step(qty, rules.lot_size) < rules.min_qty or qty * price < rules.min_notional


def closable_qty(position: Position, free_base: Decimal, rules: MarketRules) -> Decimal:
    """Qty yang bisa ditutup: floor_to_lot(min(posisi tercatat, saldo bebas venue)) (FR-TOOL-06)."""
    return floor_to_step(min(abs(position.qty), free_base), rules.lot_size)
