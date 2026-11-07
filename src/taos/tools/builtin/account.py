"""Toolset `account` (read-only): saldo, posisi, dan order terbuka dari OMS."""

from taos.tools.builtin.trading_context import TradingContext, text
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "account"
_EMPTY: dict[str, object] = {"type": "object", "properties": {}, "additionalProperties": False}


def register_account_tools(registry: ToolRegistry, ctx: TradingContext) -> None:
    oms = ctx.oms

    def get_balances() -> dict[str, object]:
        with oms.lock:
            balances = oms.venue.balances()
        return {a: {"free": text(b.free), "locked": text(b.locked)} for a, b in balances.items()}

    def get_positions() -> list[dict[str, object]]:
        with oms.lock:
            positions = [p for p in oms.journal.positions() if p.venue == ctx.venue]
        rows: list[dict[str, object]] = []
        for position in positions:
            quote = ctx.market.quote(position.symbol)
            mark = quote.mid if quote else None
            rows.append(
                {
                    "symbol": position.symbol,
                    "qty": text(position.qty),
                    "avg_entry": text(position.avg_entry),
                    "mark": text(mark),
                    "unrealized_pnl": text(position.unrealized_pnl(mark)) if mark else None,
                    "realized_pnl": text(position.realized_pnl),
                    "stop": text(position.stop_price),
                    "stop_mode": position.stop_mode,
                }
            )
        return rows

    def get_open_orders() -> list[dict[str, object]]:
        with oms.lock:
            records = oms.journal.active_orders(ctx.venue)
        return [
            {
                "client_order_id": r.client_order_id,
                "role": r.role,
                "status": r.status,
                "symbol": r.symbol,
                "side": r.side,
                "type": r.type,
                "qty": text(r.qty),
                "filled_qty": text(r.filled_qty),
                "limit_price": text(r.limit_price),
                "trigger_price": text(r.trigger_price),
            }
            for r in records
        ]

    for name, description, handler in (
        ("get_balances", "Venue balances (free and locked) per asset.", get_balances),
        ("get_positions", "Open positions with entry, mark price, PnL and stop.", get_positions),
        ("get_open_orders", "Active orders, including protective stops.", get_open_orders),
    ):
        registry.register(
            ToolEntry(
                name=name, toolset=TOOLSET, description=description, schema=_EMPTY, handler=handler
            )
        )
