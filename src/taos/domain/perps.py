"""Rumus perps murni (F6, B35): dipakai OMS, venue paper, dan Risk Engine (R12)."""

from decimal import Decimal

_ONE = Decimal(1)


def liquidation_price(entry: Decimal, leverage: Decimal, long: bool, mm: Decimal) -> Decimal:
    """Harga likuidasi margin isolated: long `entry x (1 - 1/lev + mm)`, short
    `entry x (1 + 1/lev - mm)`."""
    if leverage <= 0:
        raise ValueError("leverage must be positive")
    if long:
        return entry * (_ONE - _ONE / leverage + mm)
    return entry * (_ONE + _ONE / leverage - mm)
