"""Trade tertutup/terbuka API v1 dari ledger `trades` (F2-10) + harga keluar dan fee dari fill.

Harga keluar dan fee satu halaman dihitung dengan SATU query gabungan (bukan satu per trade):
fill venue+simbol yang sama di jendela `opened_at..closed_at`, lewat indeks `fills(at)`.
"""

from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from typing import cast

from taos.dashboard.api_journal import Json, Result, Row, num, text
from taos.dashboard.apictx import ProfileContext
from taos.dashboard.apijson import dec, iso
from taos.dashboard.paging import decode_cursor, paginate
from taos.journal.decimal_codec import from_db

_TRADES = (
    "SELECT t.rowid, {sort}, t.id, t.venue, t.symbol, st.name, i.side, o.filled_qty,"
    " o.avg_price, t.opened_at, t.closed_at, t.realized_pnl"
    " FROM trades t JOIN orders o ON o.id = t.entry_order_id"
    " JOIN order_intents i ON i.id = o.intent_id LEFT JOIN strategies st ON st.id = t.strategy_id"
    " WHERE {state} {cursor} ORDER BY {sort} DESC, t.rowid DESC LIMIT ?"
)
_STATES = {
    "closed": ("t.closed_at IS NOT NULL", "t.closed_at"),
    "open": ("t.closed_at IS NULL", "t.opened_at"),
    "all": ("1 = 1", "t.opened_at"),
}
LEGS_SQL = (
    "SELECT t.id, i.side, f.qty, f.price, f.fee, f.fee_asset"
    " FROM trades t JOIN fills f ON f.venue = t.venue AND f.at >= t.opened_at"
    "  AND (t.closed_at IS NULL OR f.at <= t.closed_at)"
    " JOIN orders o ON o.id = f.order_id"
    " JOIN order_intents i ON i.id = o.intent_id AND i.symbol = t.symbol"
    " WHERE t.id IN ({marks})"
)


def trades_sql(state: str, *, cursor: bool, symbol: bool = False, strategy: bool = False) -> str:
    where, sort = _STATES[state]
    # Filter opsional: tabel trades kecil (satu baris per siklus), urutan tetap lewat indeks waktu.
    if symbol:
        where += " AND t.symbol = ?"
    if strategy:
        where += " AND st.name = ?"
    clause = f" AND ({sort}, t.rowid) < (?, ?)" if cursor else ""
    return _TRADES.format(sort=sort, state=where, cursor=clause)


def _rows(ctx: ProfileContext, state: str, scope: str) -> tuple[list[Row], int]:
    limit = ctx.query.limit()
    cursor = ctx.query.get("cursor")
    symbol, strategy = ctx.query.text("symbol"), ctx.query.text("strategy")
    filters = tuple(v for v in (symbol, strategy) if v)
    params = tuple(decode_cursor(scope, cursor, shape="si")) if cursor is not None else ()
    sql = trades_sql(state, cursor=cursor is not None, symbol=bool(symbol), strategy=bool(strategy))
    return ctx.conn.execute(sql, (*filters, *params, limit + 1)).fetchall(), limit


def _legs(ctx: ProfileContext, ids: Sequence[str]) -> dict[str, list[Row]]:
    found: dict[str, list[Row]] = defaultdict(list)
    if not ids:
        return found
    sql = LEGS_SQL.format(marks=", ".join("?" for _ in ids))
    for row in ctx.conn.execute(sql, tuple(ids)).fetchall():
        found[str(row[0])].append(cast("Row", row))
    return found


def _exit_and_fees(
    legs: Sequence[Row], entry_side: str, closed: bool
) -> tuple[Decimal | None, Json]:
    fees: dict[str, Decimal] = defaultdict(Decimal)
    qty_out, value_out = Decimal(0), Decimal(0)
    for _tid, side, qty, price, fee, asset in legs:
        fees[str(asset)] += from_db(str(fee))
        if str(side) != entry_side:
            q = from_db(str(qty))
            qty_out += q
            value_out += q * from_db(str(price))
    exit_price = value_out / qty_out if closed and qty_out > 0 else None
    return exit_price, {a: dec(v) for a, v in sorted(fees.items())}


def trade_json(row: Row, legs: Sequence[Row]) -> Json:
    _rowid, _sort, tid, venue, symbol, strategy, side, qty, avg, opened, closed, pnl = row
    exit_price, fees = _exit_and_fees(legs, str(side), closed is not None)
    return {
        "id": str(tid),
        "venue": str(venue),
        "symbol": str(symbol),
        "strategy": text(strategy),
        "side": "long" if side == "buy" else "short",
        "qty": num(qty),
        "entry_price": num(avg),
        "exit_price": dec(exit_price),
        "opened_at": iso(str(opened)),
        "closed_at": iso(text(closed)),
        "realized_pnl": num(pnl),
        "fees": [{"asset": asset, "amount": amount} for asset, amount in fees.items()],
    }


def trades(ctx: ProfileContext) -> Result:
    state = ctx.query.choice("state", ("closed", "open", "all"), "closed")
    scope = f"trades:{state}:{ctx.query.get('symbol') or ''}:{ctx.query.get('strategy') or ''}"
    rows, limit = _rows(ctx, state, scope)
    page = paginate(scope, rows, limit=limit, key=lambda r: (str(r[1]), int(cast("int", r[0]))))
    legs = _legs(ctx, [str(r[2]) for r in page.items])
    return [trade_json(r, legs.get(str(r[2]), [])) for r in page.items], page.meta()
