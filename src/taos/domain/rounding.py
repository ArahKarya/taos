"""Pembulatan ke tick/lot dan validasi order terhadap aturan pasar (dipakai R6 dan OMS)."""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from taos.domain.types import MarketRules, OrderIntent, Side


def _is_decimal(value: object) -> bool:
    return isinstance(value, Decimal)


def _check(value: Decimal, step: Decimal) -> None:
    # Pemeriksaan runtime: anotasi tidak mencegah pemanggil mengirim float.
    if not _is_decimal(value) or not _is_decimal(step):
        raise TypeError("rounding works on Decimal only")
    if step <= 0:
        raise ValueError("step must be > 0")
    if value < 0:
        raise ValueError("value must be >= 0")


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    _check(value, step)
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def ceil_to_step(value: Decimal, step: Decimal) -> Decimal:
    _check(value, step)
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def round_price(price: Decimal, tick: Decimal, *, side: Side) -> Decimal:
    """Bulatkan harga order ke tick, ke arah yang aman bagi operator.

    Jual dibulatkan ke atas dan beli ke bawah. Untuk limit: tidak menerima kurang / tidak membayar
    lebih. Untuk stop: stop jual (melindungi long) dan stop beli (melindungi short) terpicu sedikit
    lebih awal, bukan lebih lambat.
    """
    return ceil_to_step(price, tick) if side == "sell" else floor_to_step(price, tick)


def _is_multiple(value: Decimal, step: Decimal) -> bool:
    return value % step == 0


def validate_order(
    intent: OrderIntent, rules: MarketRules, *, reference_price: Decimal
) -> tuple[str, ...]:
    """Daftar masalah order terhadap aturan pasar; kosong berarti valid (R6)."""
    problems: list[str] = []
    if intent.symbol != rules.symbol:
        problems.append(f"symbol {intent.symbol} does not match market rules for {rules.symbol}")
    if not _is_multiple(intent.qty, rules.lot_size):
        problems.append(f"qty {intent.qty} is not a multiple of lot size {rules.lot_size}")
    if intent.qty < rules.min_qty:
        problems.append(f"qty {intent.qty} is below min_qty {rules.min_qty}")
    prices = {
        "limit_price": intent.limit_price,
        "trigger_price": intent.trigger_price,
        "attached_stop_loss": intent.attached_stop_loss,
    }
    for name, price in prices.items():
        if price is not None and not _is_multiple(price, rules.tick_size):
            problems.append(f"{name} {price} is not a multiple of tick size {rules.tick_size}")
    price = intent.limit_price or intent.trigger_price or reference_price
    notional = intent.qty * price
    # Penutupan (reduce_only) tidak diblokir di sini: sisa di bawah minimum adalah dust yang
    # dicatat terpisah, bukan alasan untuk menahan posisi terbuka.
    if notional < rules.min_notional and not intent.reduce_only:
        problems.append(f"notional {notional} is below min_notional {rules.min_notional}")
    return tuple(problems)
