"""Toolset `trade`: usulkan order, batalkan, tutup posisi, ketatkan stop.

Semua order lewat `Oms.submit` (Risk Engine -> OMS). `origin` selalu `agent` dan dipaksa di sini;
skema tidak menerima origin, batas risiko, venue, atau config dari model (FR-SEC-07, FR-TOOL-07).
"""

import logging

from taos.domain.rounding import floor_to_step, round_price
from taos.domain.types import MarketRules, OrderIntent, OrderType, Side
from taos.obs.logging import NO_SESSION, current_session_id
from taos.oms.oms import Oms, SubmitResult
from taos.tools.builtin.trading_context import DECIMAL_STRING, TradingContext, text, to_decimal
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "trade"
_log = logging.getLogger("taos.tools")
_SYMBOL = {"type": "string"}
_ORDER_TYPES: tuple[OrderType, ...] = ("market", "limit", "stop_market", "stop_limit")


def register_trade_tools(registry: ToolRegistry, ctx: TradingContext) -> None:
    oms = ctx.oms

    def propose_order(  # noqa: PLR0913 - mencerminkan parameter tool
        *,
        symbol: str,
        side: Side,
        type: OrderType,
        qty: str,
        stop_loss: str | None = None,
        limit_price: str | None = None,
        trigger_price: str | None = None,
        leverage: str | None = None,
        rationale: str = "",
    ) -> dict[str, object]:
        _one_entry_per_signal(ctx, side)
        intent = _build_intent(
            ctx,
            symbol=symbol,
            side=side,
            order_type=type,
            qty=qty,
            stop_loss=stop_loss,
            limit_price=limit_price,
            trigger_price=trigger_price,
            leverage=leverage,
            rationale=rationale,
        )
        return _result(oms.submit(intent), oms)

    def cancel_order(client_order_id: str) -> dict[str, object]:
        with oms.lock:
            record = oms.journal.order_by_client_id(client_order_id)
        if record is None or record.venue != ctx.venue:
            raise ValueError(f"unknown order {client_order_id}")
        if record.role == "protective_stop":
            # Membatalkan stop proteksi = menambah risiko; pakai move_stop atau close_position.
            raise ValueError(
                "protective stops cannot be cancelled; use move_stop or close_position"
            )
        ack = oms.cancel(client_order_id)
        return {
            "client_order_id": client_order_id,
            "cancelled": ack.accepted,
            "status": ack.status,
            "reason": ack.reason,
        }

    def close_position(symbol: str, fraction: str = "1") -> dict[str, object]:
        ctx.require_symbol(symbol)
        _require_ownership(ctx, symbol)
        share = to_decimal(fraction, "fraction")
        if share > 1:
            raise ValueError("fraction must be between 0 and 1")
        if share == 1:
            result = oms.close_position(ctx.venue, symbol, origin="agent", reason="agent close")
        else:
            with oms.lock:
                position = oms.journal.position(ctx.venue, symbol)
            if position is None or position.qty == 0:
                raise ValueError(f"no open position in {symbol}")
            result = oms.reduce_position(
                ctx.venue,
                symbol,
                abs(position.qty) * share,
                origin="agent",
                reason="agent partial close",
            )
        if result is None:
            raise ValueError(f"nothing to close in {symbol} (no position or market unavailable)")
        return _result(result, oms)

    def move_stop(symbol: str, new_stop: str) -> dict[str, object]:
        ctx.require_symbol(symbol)
        outcome = oms.move_stop(ctx.venue, symbol, to_decimal(new_stop, "new_stop"))
        return {
            "moved": outcome.ok,
            "reason": outcome.reason,
            "old_stop": text(outcome.old_stop),
            "new_stop": text(outcome.new_stop),
        }

    _register(registry, propose_order, cancel_order, close_position, move_stop)


def _build_intent(  # noqa: PLR0913 - mencerminkan parameter tool
    ctx: TradingContext,
    *,
    symbol: str,
    side: Side,
    order_type: OrderType,
    qty: str,
    stop_loss: str | None,
    limit_price: str | None,
    trigger_price: str | None,
    rationale: str,
    leverage: str | None = None,
) -> OrderIntent:
    amount = to_decimal(qty, "qty")
    limit = to_decimal(limit_price, "limit_price") if limit_price else None
    trigger = to_decimal(trigger_price, "trigger_price") if trigger_price else None
    stop = to_decimal(stop_loss, "stop_loss") if stop_loss else None
    # Leverage hanya usulan: R11/R12 Risk Engine yang memutuskan (perps, B35).
    lever = to_decimal(leverage, "leverage") if leverage else None
    rules = _rules_for(ctx, symbol)
    if rules is not None:
        amount = floor_to_step(amount, rules.lot_size)
        limit = round_price(limit, rules.tick_size, side=side) if limit else None
        trigger = round_price(trigger, rules.tick_size, side=side) if trigger else None
        stop_side: Side = "sell" if side == "buy" else "buy"
        stop = round_price(stop, rules.tick_size, side=stop_side) if stop else None
    if amount <= 0:
        raise ValueError("qty rounds to zero for this symbol's lot size")
    session = current_session_id()
    return OrderIntent(
        venue=ctx.venue,
        symbol=symbol,
        side=side,
        type=order_type,
        qty=amount,
        limit_price=limit,
        trigger_price=trigger,
        attached_stop_loss=stop,
        leverage=lever,
        origin="agent",  # dipaksa kode; model tidak bisa memilih origin (FR-SEC-07)
        strategy_id=ctx.strategy_id,
        signal_id=ctx.signal_id,
        rationale=rationale[:2000],
        session_id="" if session == NO_SESSION else session,
    )


def _one_entry_per_signal(ctx: TradingContext, side: Side) -> None:
    """Agent strategi: satu sinyal (satu candle) = paling banyak satu order pembuka disetujui,
    long maupun short (B36)."""
    del side
    if ctx.signal_id is None:
        return
    with ctx.oms.lock:
        row = ctx.oms.journal.connection.execute(
            "SELECT 1 FROM order_intents i JOIN risk_decisions d ON d.intent_id = i.id"
            " WHERE i.signal_id = ? AND i.reduce_only = 0 AND d.decision = 'approved' LIMIT 1",
            (ctx.signal_id,),
        ).fetchone()
    if row is not None:
        raise ValueError("an entry for this signal was already approved; one entry per signal")


def _require_ownership(ctx: TradingContext, symbol: str) -> None:
    """Agent strategi hanya boleh menutup posisi milik strategi itu."""
    if not ctx.strategy_id:
        return
    with ctx.oms.lock:
        position = ctx.oms.journal.position(ctx.venue, symbol)
    if position is not None and position.strategy_id != ctx.strategy_id:
        raise ValueError(f"the {symbol} position belongs to another owner")


def _rules_for(ctx: TradingContext, symbol: str) -> MarketRules | None:
    """Aturan lot/tick untuk pembulatan, atau None agar Risk Engine yang menolak dan mencatat.

    Simbol di luar daftar tidak pernah ditanyakan ke venue (S7: simbol buatan model tidak boleh
    memicu panggilan jaringan atau error sebelum keputusan risk tercatat).
    """
    if symbol not in ctx.symbols:
        return None
    try:
        with ctx.oms.lock:
            return ctx.oms.venue.market_rules(symbol)
    except Exception as exc:  # fail-closed: Risk Engine menolak tanpa aturan
        _log.warning("market rules for %s unavailable: %s", symbol, exc)
        return None


def _result(result: SubmitResult, oms: Oms) -> dict[str, object]:
    decision = result.decision
    failed = [
        {"check": c.name, "value": c.value, "limit": c.limit, "detail": c.detail}
        for c in decision.checks
        if not c.passed
    ]
    with oms.lock:
        record = oms.journal.order(result.order_id) if result.order_id else None
    order = None
    if record is not None:
        order = {
            "filled_qty": text(record.filled_qty),
            "avg_price": text(record.avg_price),
            "role": record.role,
        }
    return {
        "approved": decision.approved,
        "status": result.status,
        "client_order_id": result.client_order_id,
        "failed_check": decision.failed_check,
        "category": decision.failure_category,
        "reason": decision.reason,
        "failed_checks": failed,
        "order": order,
    }


def _register(
    registry: ToolRegistry, propose: object, cancel: object, close: object, move: object
) -> None:
    decimal = dict(DECIMAL_STRING)
    specs: list[tuple[str, str, dict[str, object], list[str], object, int]] = [
        (
            "propose_order",
            "Propose an order. The Risk Engine decides; read 'approved', 'status' and 'reason'. "
            "Opening orders need stop_loss. Amounts are decimal strings. On perpetual futures "
            "'sell' with no position opens a short; leverage (default 1) is capped by risk limits.",
            {
                "symbol": _SYMBOL,
                "side": {"type": "string", "enum": ["buy", "sell"]},
                "type": {"type": "string", "enum": list(_ORDER_TYPES)},
                "qty": decimal,
                "stop_loss": decimal,
                "limit_price": decimal,
                "trigger_price": decimal,
                "leverage": decimal,
                "rationale": {"type": "string", "maxLength": 2000},
            },
            ["symbol", "side", "type", "qty"],
            propose,
            30,
        ),
        (
            "cancel_order",
            "Cancel an active order (not protective stops).",
            {"client_order_id": {"type": "string"}},
            ["client_order_id"],
            cancel,
            15,
        ),
        (
            "close_position",
            "Close a position at market; fraction '0.5' closes half.",
            {"symbol": _SYMBOL, "fraction": decimal},
            ["symbol"],
            close,
            30,
        ),
        (
            "move_stop",
            "Tighten the stop of an open long or short position (never loosens).",
            {"symbol": _SYMBOL, "new_stop": decimal},
            ["symbol", "new_stop"],
            move,
            30,
        ),
    ]
    for name, description, properties, required, handler, timeout in specs:
        registry.register(
            ToolEntry(
                name=name,
                toolset=TOOLSET,
                description=description,
                schema={
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                handler=handler,  # type: ignore[arg-type]
                timeout_s=timeout,
            )
        )
