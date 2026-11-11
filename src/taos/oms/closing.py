"""Penutupan, pengurangan, dan geser stop (FR-TOOL-06), sadar arah posisi (F6, B36).

Dipisah dari `oms.py` agar file tetap kecil; semua fungsi dipanggil lewat method `Oms` yang sama
dan berjalan di bawah lock profil OMS.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

from taos.domain.rounding import floor_to_step, round_price
from taos.domain.types import OrderIntent

if TYPE_CHECKING:
    from taos.oms.oms import MoveStopResult, Oms, Origin, SubmitResult

_log = logging.getLogger("taos.oms")


def close_position(  # noqa: PLR0913 - meneruskan argumen Oms.close_position
    oms: Oms,
    venue: str,
    symbol: str,
    *,
    origin: Origin,
    reason: str,
    signal_id: str | None = None,
) -> SubmitResult | None:
    with oms.lock:
        oms.sync()  # status order dan saldo terkini sebelum menghitung qty
        position = oms.journal.position(venue, symbol)
        if position is None or position.qty == 0:
            return None
        if not oms.venue.is_tradable(symbol):
            # Jangan batalkan stop yang masih bekerja jika penutupan tidak bisa dieksekusi.
            _log.error("cannot close %s now: venue not tradable; keeping its stop", symbol)
            return None
        oms.cancel_reducing(venue, symbol)
        rules = oms.venue.market_rules(symbol)
        qty = oms.closable(position, rules)
        if qty <= 0:
            return None
        intent = OrderIntent(
            venue=venue,
            symbol=symbol,
            side=position.closing_side,
            type="market",
            qty=qty,
            reduce_only=True,
            origin=origin,
            strategy_id=position.strategy_id or "",
            signal_id=signal_id,
            rationale=reason,
        )
        result = oms.submit(intent, role="close")
        if not result.accepted:
            # Penutupan gagal setelah stop dibatalkan: pasang stop lagi (review silang B15).
            oms.protect(venue, symbol)
        return result


def reduce_position(  # noqa: PLR0913 - meneruskan argumen Oms.reduce_position
    oms: Oms, venue: str, symbol: str, qty: Decimal, *, origin: Origin, reason: str
) -> SubmitResult | None:
    """Kurangi sebagian posisi: batalkan stop, jual, lalu stop dipasang ulang untuk sisanya."""
    with oms.lock:
        oms.sync()
        position = oms.journal.position(venue, symbol)
        if position is None or position.qty == 0:
            return None
        oms.cancel_reducing(venue, symbol)
        rules = oms.venue.market_rules(symbol)
        amount = floor_to_step(min(qty, oms.closable(position, rules)), rules.lot_size)
        if amount <= 0:
            oms.protect(venue, symbol)
            return None
        intent = OrderIntent(
            venue=venue,
            symbol=symbol,
            side=position.closing_side,
            type="market",
            qty=amount,
            reduce_only=True,
            origin=origin,
            strategy_id=position.strategy_id or "",
            rationale=reason,
        )
        result = oms.submit(intent, role="close")
        oms.protect(venue, symbol)  # sisa posisi mendapat stop dengan ukuran baru
        return result


def move_stop(oms: Oms, venue: str, symbol: str, new_stop: Decimal) -> MoveStopResult:
    """Geser stop posisi. Hanya boleh mengetatkan (B9, FR-TOOL-06): naik untuk long, turun
    untuk short (B36)."""
    from taos.oms.oms import MoveStopResult  # noqa: PLC0415 - hindari impor melingkar

    with oms.lock:
        position = oms.journal.position(venue, symbol)
        if position is None or position.qty == 0:
            return MoveStopResult(False, "no open position")
        rules = oms.venue.market_rules(symbol)
        short = position.qty < 0
        target = round_price(new_stop, rules.tick_size, side=position.closing_side)
        old = position.stop_price
        if old is not None and (target >= old if short else target <= old):
            return MoveStopResult(False, f"stop {target} would loosen the current {old}", old)
        quote = oms.builder.market_quote(symbol)
        if quote is None or (oms.clock() - quote.source_ts).total_seconds() > (
            oms.builder.max_price_age_s
        ):
            # Bid basi bisa lebih tinggi dari pasar: stop baru langsung tersentuh (review B15).
            return MoveStopResult(False, "no fresh price; stop not moved", old)
        if short and target <= quote.ask:
            return MoveStopResult(False, "new stop must be above the ask (outside spread)", old)
        if not short and target >= quote.bid:
            return MoveStopResult(False, "new stop must be below the bid (outside spread)", old)
        with oms.journal.transaction() as conn:
            stop_id = oms.journal.stop_order_id(venue, symbol)
            oms.journal.save_position(
                conn, replace(position, stop_price=target), stop_order_id=stop_id
            )
        if position.stop_mode != "guardian":
            # Stop native lama dibatalkan dan dipasang ulang di harga baru.
            oms.protect(venue, symbol)
        return MoveStopResult(True, "moved", old, target)
