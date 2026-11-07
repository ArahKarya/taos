"""Perakitan toolset trading dan pemeriksa gerbang berhenti untuk order (FR-CORE-05)."""

import json
from typing import cast

from taos.core.stop_gate import Nudge, TurnView
from taos.tools.builtin.account import register_account_tools
from taos.tools.builtin.journal_tools import register_journal_tools
from taos.tools.builtin.market import register_market_tools
from taos.tools.builtin.trade import register_trade_tools
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.registry import ToolRegistry

TRADING_TOOLSETS = ("market", "account", "trade", "journal")
_UNCERTAIN = frozenset({"SUBMITTING"})
_ORDER_TOOLS = frozenset({"propose_order", "close_position"})
# Tool yang menampilkan status order terkini; memanggilnya berarti hasil order sudah dibaca.
_STATUS_READERS = frozenset({"get_open_orders", "get_trade", "get_positions"})


def register_trading_tools(registry: ToolRegistry, ctx: TradingContext) -> None:
    register_market_tools(registry, ctx)
    register_account_tools(registry, ctx)
    register_trade_tools(registry, ctx)
    register_journal_tools(registry, ctx)


def unread_order_checker(view: TurnView) -> Nudge | None:
    """Tolak jawaban final jika order yang diusulkan giliran ini belum diketahui hasilnya.

    Status SUBMITTING berarti OMS belum tahu apakah order sampai di venue; agent harus memeriksa
    (get_open_orders / get_trade) sebelum melapor ke operator.
    """
    uncertain: list[str] = []
    for result in view.tool_results:
        if result.name in _STATUS_READERS and result.ok:
            uncertain.clear()
            continue
        if result.name not in _ORDER_TOOLS or not result.ok:
            continue
        data = _data(result.content)
        if data.get("status") in _UNCERTAIN:
            uncertain.append(str(data.get("client_order_id")))
    if not uncertain:
        return None
    ids = ", ".join(uncertain)
    return Nudge(
        f"The outcome of order(s) {ids} is not known yet (SUBMITTING). Check them with "
        "get_trade or get_open_orders and report the actual result."
    )


def _data(content: str) -> dict[str, object]:
    try:
        envelope: object = json.loads(content)
    except json.JSONDecodeError:
        return {}
    if not isinstance(envelope, dict):
        return {}
    data = cast("dict[str, object]", envelope).get("data")
    return cast("dict[str, object]", data) if isinstance(data, dict) else {}
