"""Perakitan toolset trading dan pemeriksa gerbang berhenti untuk order (FR-CORE-05)."""

import json
from typing import cast

from taos.core.stop_gate import Nudge, TurnView
from taos.tools.builtin.account import register_account_tools
from taos.tools.builtin.journal_tools import register_journal_tools
from taos.tools.builtin.market import register_market_tools
from taos.tools.builtin.trade import register_trade_tools
from taos.tools.builtin.trading_context import TradingContext
from taos.tools.dispatch import ToolResult
from taos.tools.registry import ToolRegistry

TRADING_TOOLSETS = ("market", "account", "trade", "journal")
_UNCERTAIN = frozenset({"SUBMITTING"})
_ORDER_TOOLS = frozenset({"propose_order", "close_position"})
# Tool yang menampilkan status order; hanya membaca order yang disebut yang menyelesaikannya.
_STATUS_READERS = frozenset({"get_open_orders", "get_trade"})
# Kegagalan yang pasti terjadi sebelum order dikirim: validasi argumen atau ValueError handler.
_NOT_SENT_PREFIXES = ("invalid arguments", "ValueError:", "tool ")
_TIMEOUT_MARK = "timed out"


def register_trading_tools(registry: ToolRegistry, ctx: TradingContext) -> None:
    register_market_tools(registry, ctx)
    register_account_tools(registry, ctx)
    register_trade_tools(registry, ctx)
    register_journal_tools(registry, ctx)


def unread_order_checker(view: TurnView) -> Nudge | None:
    """Tolak jawaban final jika hasil order dari giliran ini belum diketahui (FR-CORE-05).

    Tidak pasti: status SUBMITTING, atau panggilan order yang timeout/gagal tak terduga (handler
    mungkin masih berjalan dan mengirim order). Selesai hanya bila agent membaca order itu lewat
    get_trade/get_open_orders; order tanpa id selesai dengan pembacaan status apa pun.
    """
    pending: list[str | None] = []
    for result in view.tool_results:
        if result.name in _STATUS_READERS and result.ok:
            pending = [cid for cid in pending if cid is not None and cid not in result.content]
        elif result.name in _ORDER_TOOLS:
            pending.extend(_uncertain(result))
    if not pending:
        return None
    named = [cid for cid in pending if cid is not None]
    which = f"order(s) {', '.join(named)}" if named else "the last order call"
    return Nudge(
        f"The outcome of {which} is not known yet. Check with get_trade or get_open_orders "
        "and report the actual result; do not assume it filled or failed."
    )


def _uncertain(result: ToolResult) -> list[str | None]:
    if result.ok:
        data = _data(result.content)
        if data.get("status") in _UNCERTAIN:
            return [str(data.get("client_order_id"))]
        return []
    error = _error(result.content)
    if _TIMEOUT_MARK in error or not error.startswith(_NOT_SENT_PREFIXES):
        return [None]
    return []


def _error(content: str) -> str:
    try:
        envelope: object = json.loads(content)
    except json.JSONDecodeError:
        return ""
    if not isinstance(envelope, dict):
        return ""
    error = cast("dict[str, object]", envelope).get("error")
    return error if isinstance(error, str) else ""


def _data(content: str) -> dict[str, object]:
    try:
        envelope: object = json.loads(content)
    except json.JSONDecodeError:
        return {}
    if not isinstance(envelope, dict):
        return {}
    data = cast("dict[str, object]", envelope).get("data")
    return cast("dict[str, object]", data) if isinstance(data, dict) else {}
