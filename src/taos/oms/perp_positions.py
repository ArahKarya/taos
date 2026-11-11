"""Matematika posisi perps (F6-1, B35/B36). Murni dan Decimal.

- Qty bertanda: > 0 long, < 0 short. Fee perps selalu dalam quote (USDC) dan masuk PnL terealisasi.
- Menambah posisi searah: harga rata-rata tertimbang. Mengurangi: PnL = (harga - rata-rata) x qty
  yang ditutup x tanda posisi. Fill yang melewati nol (membalik arah) dibatasi sampai flat dan
  dicatat sebagai error: posisi baru arah lain harus dibuka oleh order terpisah.
- Harga likuidasi isolated: long `entry x (1 - 1/lev + mm)`, short `entry x (1 + 1/lev - mm)`.
"""

import logging
from dataclasses import replace
from decimal import Decimal

from taos.domain.types import Fill, Position
from taos.oms.positions import PositionUpdate

_ZERO = Decimal(0)
_ONE = Decimal(1)
DEFAULT_MAINTENANCE = Decimal("0.005")  # fallback bila metadata aset tidak tersedia
_log = logging.getLogger("taos.oms")


def apply_perp_fill(
    position: Position | None,
    fill: Fill,
    *,
    venue: str,
    leverage: Decimal | None = None,
    maintenance: Decimal = DEFAULT_MAINTENANCE,
) -> PositionUpdate:
    current = position or Position(venue, fill.symbol, _ZERO, _ZERO)
    delta = fill.qty if fill.side == "buy" else -fill.qty
    if current.qty == 0 or (current.qty > 0) == (delta > 0):
        return _increase(current, delta, fill, leverage, maintenance)
    return _reduce(current, delta, fill)


def _increase(
    position: Position, delta: Decimal, fill: Fill, leverage: Decimal | None, mm: Decimal
) -> PositionUpdate:
    new_qty = position.qty + delta
    average = (abs(position.qty) * position.avg_entry + abs(delta) * fill.price) / abs(new_qty)
    lev = leverage or position.leverage or _ONE
    updated = replace(
        position,
        qty=new_qty,
        avg_entry=average,
        leverage=lev,
        liquidation_price=liquidation_price(average, lev, new_qty > 0, mm),
        realized_pnl=position.realized_pnl - fill.fee,
    )
    return PositionUpdate(updated, -fill.fee, fill.qty, _ZERO)


def _reduce(position: Position, delta: Decimal, fill: Fill) -> PositionUpdate:
    closed = min(abs(delta), abs(position.qty))
    if abs(delta) > abs(position.qty):
        _log.error("perp fill %s flips position %s; capped at flat", delta, position.qty)
    sign = _ONE if position.qty > 0 else -_ONE
    realized = (fill.price - position.avg_entry) * closed * sign - fill.fee
    remaining = position.qty - closed * sign
    open_ = remaining != 0
    updated = replace(
        position,
        qty=remaining,
        avg_entry=position.avg_entry if open_ else _ZERO,
        realized_pnl=position.realized_pnl + realized,
        stop_price=position.stop_price if open_ else None,
        stop_mode=position.stop_mode if open_ else None,
        strategy_id=position.strategy_id if open_ else None,
        leverage=position.leverage if open_ else None,
        liquidation_price=position.liquidation_price if open_ else None,
    )
    return PositionUpdate(updated, realized, fill.qty, _ZERO)


def liquidation_price(entry: Decimal, leverage: Decimal, long: bool, mm: Decimal) -> Decimal:
    if leverage <= 0:
        raise ValueError("leverage must be positive")
    if long:
        return entry * (_ONE - _ONE / leverage + mm)
    return entry * (_ONE + _ONE / leverage - mm)


def margin(notional: Decimal, leverage: Decimal) -> Decimal:
    return notional / leverage


def unrealized(position: Position, mark: Decimal) -> Decimal:
    return (mark - position.avg_entry) * position.qty


def funding_payment(position: Position, mark: Decimal, rate: Decimal) -> Decimal:
    """Arus kas funding untuk posisi (negatif = dibayar). Long membayar saat rate positif."""
    return -position.qty * mark * rate
