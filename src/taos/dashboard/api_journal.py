"""Daftar journal API v1: posisi, order, fill, sinyal, keputusan risk (U1).

Semua SELECT berparameter dengan paginasi keyset `(waktu, rowid)` yang memakai indeks waktu
tabelnya (migrasi trades 0012 untuk signals/fills/risk_decisions). Klausa cursor adalah konstanta
kode, bukan masukan pengguna.
"""

import json
from collections.abc import Sequence
from typing import cast

from taos.dashboard.apictx import ProfileContext
from taos.dashboard.apijson import dec, iso, safe_text
from taos.dashboard.paging import Key, decode_cursor, paginate
from taos.journal.decimal_codec import from_db

type Row = tuple[object, ...]
type Json = dict[str, object]
type Result = tuple[object, dict[str, object]]

OPEN_STATUSES = ("PROPOSED", "APPROVED", "SUBMITTING", "SUBMITTED", "PARTIALLY_FILLED")


def num(value: object) -> str | None:
    return dec(from_db(str(value))) if value is not None and value != "" else None


def text(value: object) -> str | None:
    return None if value is None else str(value)


def keyset(  # noqa: PLR0913 - satu query keyset, semua bagian eksplisit
    ctx: ProfileContext,
    scope: str,
    template: str,
    *,
    fields: dict[str, str],
    params: Sequence[object],
    clause: str,
) -> tuple[list[Row], int]:
    """Jalankan `template` (berisi `{cursor}`, diakhiri ORDER BY ... LIMIT ?) dengan cursor."""
    limit = ctx.query.limit()
    cursor = ctx.query.get("cursor")
    extra: list[object] = []
    where = ""
    if cursor is not None:
        where = clause
        extra = list(decode_cursor(scope, cursor, shape="si"))
    sql = template.format(cursor=where, **fields)
    return ctx.conn.execute(sql, (*params, *extra, limit + 1)).fetchall(), limit


def _time_key(row: Row) -> Key:
    return (str(row[1]), int(cast("int", row[0])))


# --- posisi ---------------------------------------------------------------------------------

_POSITIONS = (
    "SELECT p.venue, p.symbol, p.id, p.qty, p.avg_entry, p.stop_price, p.stop_mode, p.leverage,"
    " p.liquidation_price, p.realized_pnl, p.unrealized_pnl, st.name, t.opened_at, p.updated_at"
    " FROM positions p LEFT JOIN strategies st ON st.id = p.strategy_id"
    " LEFT JOIN trades t ON t.venue = p.venue AND t.symbol = p.symbol AND t.closed_at IS NULL"
    " ORDER BY p.venue, p.symbol"
)


def open_position_rows(ctx: ProfileContext) -> list[Row]:
    # Tabel posisi kecil (satu baris per venue+simbol): saring qty 0 dengan Decimal, bukan SQL.
    return [r for r in ctx.conn.execute(_POSITIONS).fetchall() if from_db(str(r[3])) != 0]


def position_json(row: Row) -> Json:
    venue, symbol, pid, qty_raw, avg, stop, mode, lev, liq, realized, unrealized = row[:11]
    strategy, opened, updated = row[11:]
    qty = from_db(str(qty_raw))
    avg_entry = from_db(str(avg)) if avg is not None else None
    leverage = from_db(str(lev)) if lev is not None else None
    margin = None
    if leverage and avg_entry is not None:
        margin = abs(qty) * avg_entry / leverage
    return {
        "id": str(pid),
        "venue": str(venue),
        "symbol": str(symbol),
        "side": "long" if qty > 0 else "short",
        "qty": dec(abs(qty)),
        "avg_entry": dec(avg_entry),
        "stop_price": num(stop),
        "stop_mode": text(mode),
        "protected": stop is not None,
        "leverage": dec(leverage),
        "liquidation_price": num(liq),
        "margin": dec(margin),
        "realized_pnl": num(realized),
        "unrealized_pnl": num(unrealized),
        "strategy": text(strategy),
        "opened_at": iso(text(opened)),
        "updated_at": iso(text(updated)),
    }


def positions(ctx: ProfileContext) -> Result:
    rows = open_position_rows(ctx)
    cursor = ctx.query.get("cursor")
    if cursor is not None:
        after = tuple(decode_cursor("positions", cursor, shape="ss"))
        rows = [r for r in rows if (str(r[0]), str(r[1])) > after]
    limit = ctx.query.limit()
    page = paginate("positions", rows, limit=limit, key=lambda r: (str(r[0]), str(r[1])))
    return [position_json(r) for r in page.items], page.meta()


# --- order ----------------------------------------------------------------------------------

ORDERS_SQL = (
    "SELECT o.rowid, o.created_at, o.id, o.client_order_id, o.venue_order_id, i.venue, i.symbol,"
    " o.role, i.side, i.type, o.status, o.qty, o.filled_qty, o.avg_price, i.limit_price,"
    " i.trigger_price, i.reduce_only, i.origin, st.name, o.parent_order_id, o.updated_at"
    " FROM orders o JOIN order_intents i ON i.id = o.intent_id"
    " LEFT JOIN strategies st ON st.id = i.strategy_id"
    " WHERE {state} {cursor} ORDER BY o.created_at DESC, o.rowid DESC LIMIT ?"
)
OPEN_CLAUSE = "o.status IN ({})".format(", ".join(f"'{s}'" for s in OPEN_STATUSES))
_ORDER_CURSOR = " AND (o.created_at, o.rowid) < (?, ?)"


def order_json(row: Row) -> Json:
    _rowid, created, oid, coid, void, venue, symbol, role, side, kind, status = row[:11]
    qty, filled, avg, limit_price, trigger, reduce_only, origin, strategy, parent = row[11:20]
    return {
        "id": str(oid),
        "client_order_id": str(coid),
        "venue_order_id": text(void),
        "venue": str(venue),
        "symbol": str(symbol),
        "role": str(role),
        "side": str(side),
        "type": str(kind),
        "status": str(status),
        "qty": num(qty),
        "filled_qty": num(filled),
        "avg_price": num(avg),
        "limit_price": num(limit_price),
        "trigger_price": num(trigger),
        "reduce_only": bool(reduce_only),
        "origin": str(origin),
        "strategy": text(strategy),
        "parent_order_id": text(parent),
        "created_at": iso(str(created)),
        "updated_at": iso(text(row[20])),
    }


def orders(ctx: ProfileContext) -> Result:
    state = ctx.query.choice("state", ("open", "all"), "open")
    fields = {"state": OPEN_CLAUSE if state == "open" else "1 = 1"}
    rows, limit = keyset(
        ctx, f"orders:{state}", ORDERS_SQL, fields=fields, params=(), clause=_ORDER_CURSOR
    )
    page = paginate(f"orders:{state}", rows, limit=limit, key=_time_key)
    return [order_json(r) for r in page.items], page.meta()


def count_open_orders(ctx: ProfileContext) -> int:
    row = ctx.conn.execute(f"SELECT COUNT(*) FROM orders o WHERE {OPEN_CLAUSE}").fetchone()  # noqa: S608
    return int(row[0])


# --- fill -----------------------------------------------------------------------------------

FILLS_SQL = (
    "SELECT f.rowid, f.at, f.id, f.order_id, f.venue, i.symbol, i.side, o.role, f.qty, f.price,"
    " f.fee, f.fee_asset, st.name"
    " FROM fills f JOIN orders o ON o.id = f.order_id JOIN order_intents i ON i.id = o.intent_id"
    " LEFT JOIN strategies st ON st.id = i.strategy_id"
    " WHERE {symbol} {cursor} ORDER BY f.at DESC, f.rowid DESC LIMIT ?"
)
_FILL_CURSOR = " AND (f.at, f.rowid) < (?, ?)"


def fill_json(row: Row) -> Json:
    _rowid, at, fid, order_id, venue, symbol, side, role, qty, price, fee, fee_asset, st = row
    return {
        "id": str(fid),
        "order_id": str(order_id),
        "venue": str(venue),
        "symbol": str(symbol),
        "side": str(side),
        "role": str(role),
        "qty": num(qty),
        "price": num(price),
        "fee": num(fee),
        "fee_asset": str(fee_asset),
        "at": iso(str(at)),
        "strategy": text(st),
    }


def fills(ctx: ProfileContext) -> Result:
    symbol = ctx.query.text("symbol")
    fields = {"symbol": "i.symbol = ?" if symbol else "1 = 1"}
    scope = f"fills:{symbol or ''}"
    params = (symbol,) if symbol else ()
    rows, limit = keyset(ctx, scope, FILLS_SQL, fields=fields, params=params, clause=_FILL_CURSOR)
    page = paginate(scope, rows, limit=limit, key=_time_key)
    return [fill_json(r) for r in page.items], page.meta()


# --- sinyal ---------------------------------------------------------------------------------

SIGNALS_SQL = (
    "SELECT s.rowid, s.created_at, s.id, COALESCE(st.name, s.strategy_id), s.venue, s.symbol,"
    " s.direction, s.strength, s.source, s.rationale, r.decision, r.failed_check, r.details_json"
    " FROM signals s LEFT JOIN strategies st ON st.id = s.strategy_id"
    " LEFT JOIN risk_decisions r ON r.id = (SELECT r2.id FROM order_intents i2"
    "  JOIN risk_decisions r2 ON r2.intent_id = i2.id WHERE i2.signal_id = s.id"
    "  ORDER BY r2.rowid DESC LIMIT 1)"
    " WHERE {strategy} {cursor} ORDER BY s.created_at DESC, s.rowid DESC LIMIT ?"
)
_SIGNAL_CURSOR = " AND (s.created_at, s.rowid) < (?, ?)"


def check_details(raw: object) -> list[Json]:
    try:
        value: object = json.loads(str(raw)) if raw is not None else []
    except ValueError:
        return []
    items = cast("list[object]", value) if isinstance(value, list) else []
    return [cast("Json", d) for d in items if isinstance(d, dict)]


def failure_reason(details: object, failed: object) -> str | None:
    if failed is None:
        return None
    found = (str(d.get("detail") or "") for d in check_details(details) if d.get("check") == failed)
    return safe_text(next(found, ""))


def signal_json(row: Row) -> Json:
    _rowid, at, sid, strategy, venue, symbol, direction, strength, source, rationale = row[:10]
    decision, failed, details = row[10:]
    return {
        "id": str(sid),
        "at": iso(str(at)),
        "strategy": str(strategy),
        "venue": str(venue),
        "symbol": str(symbol),
        "direction": str(direction),
        "strength": num(strength),
        "source": str(source),
        "rationale": safe_text(rationale),
        "decision": text(decision),
        "failed_check": text(failed),
        "reason": failure_reason(details, failed),
    }


def signals(ctx: ProfileContext) -> Result:
    strategy = ctx.query.text("strategy")
    clause = "s.strategy_id IN (SELECT id FROM strategies WHERE name = ?)"
    fields = {"strategy": clause if strategy else "1 = 1"}
    scope = f"signals:{strategy or ''}"
    params = (strategy,) if strategy else ()
    rows, limit = keyset(
        ctx, scope, SIGNALS_SQL, fields=fields, params=params, clause=_SIGNAL_CURSOR
    )
    page = paginate(scope, rows, limit=limit, key=_time_key)
    return [signal_json(r) for r in page.items], page.meta()


# --- keputusan risk -------------------------------------------------------------------------

DECISIONS_SQL = (
    "SELECT r.rowid, r.decided_at, r.id, r.intent_id, r.decision, r.failed_check,"
    " r.failure_category, r.details_json, r.config_hash, i.venue, i.symbol, i.side, i.type,"
    " i.qty, i.limit_price, i.trigger_price, i.attached_stop_loss, i.reduce_only, i.leverage,"
    " i.origin, i.rationale, i.created_at, st.name,"
    " (SELECT o.id FROM orders o WHERE o.intent_id = i.id ORDER BY o.rowid LIMIT 1)"
    " FROM risk_decisions r JOIN order_intents i ON i.id = r.intent_id"
    " LEFT JOIN strategies st ON st.id = i.strategy_id"
    " WHERE {outcome} {cursor} ORDER BY r.decided_at DESC, r.rowid DESC LIMIT ?"
)
_DECISION_CURSOR = " AND (r.decided_at, r.rowid) < (?, ?)"


def _check_status(item: Json, failed: object) -> str:
    if item.get("applicable") is False:
        return "skipped"
    passed = item.get("passed")
    if passed is True:
        return "passed"
    if passed is False:
        return "failed"
    # Baris lama tanpa flag: hanya pemeriksaan yang tercatat gagal yang pasti diketahui.
    return "failed" if item.get("check") == failed else "unknown"


def checks_json(details: object, failed: object) -> list[Json]:
    return [
        {
            "check": str(d.get("check", "")),
            "status": _check_status(d, failed),
            "category": text(d.get("category")),
            "value": str(d.get("value") or ""),
            "limit": str(d.get("limit") or ""),
            "detail": safe_text(d.get("detail") or ""),
        }
        for d in check_details(details)
    ]


def _intent_json(row: Row) -> Json:
    venue, symbol, side, kind, qty, limit_price, trigger, stop, reduce_only, lev = row[9:19]
    return {
        "venue": str(venue),
        "symbol": str(symbol),
        "side": str(side),
        "type": str(kind),
        "qty": num(qty),
        "limit_price": num(limit_price),
        "trigger_price": num(trigger),
        "stop_loss": num(stop),
        "reduce_only": bool(reduce_only),
        "leverage": num(lev),
        "origin": str(row[19]),
        "rationale": safe_text(row[20]),
        "created_at": iso(str(row[21])),
    }


def decision_json(row: Row) -> Json:
    _rowid, decided, did, intent_id, outcome, failed, category, details, config_hash = row[:9]
    return {
        "id": str(did),
        "intent_id": str(intent_id),
        "decided_at": iso(str(decided)),
        "outcome": str(outcome),
        "failed_check": text(failed),
        "failure_category": text(category),
        "intent": _intent_json(row),
        "strategy": text(row[22]),
        "order_id": text(row[23]),
        "checks": checks_json(details, failed),
        "config_hash": str(config_hash),
    }


STRATEGY_CLAUSE = " AND i.strategy_id IN (SELECT id FROM strategies WHERE name = ?)"


def decisions(ctx: ProfileContext) -> Result:
    outcome = ctx.query.choice("outcome", ("approved", "rejected", "all"), "all")
    strategy = ctx.query.text("strategy")  # U2: keputusan satu strategi
    where = "r.decision = ?" if outcome != "all" else "1 = 1"
    fields = {"outcome": where + (STRATEGY_CLAUSE if strategy else "")}
    # Cursor lama tanpa filter strategi tetap sah: scope hanya bertambah saat filter dipakai.
    scope = f"decisions:{outcome}" + (f":{strategy}" if strategy else "")
    params = (*((outcome,) if outcome != "all" else ()), *((strategy,) if strategy else ()))
    rows, limit = keyset(
        ctx, scope, DECISIONS_SQL, fields=fields, params=params, clause=_DECISION_CURSOR
    )
    page = paginate(scope, rows, limit=limit, key=_time_key)
    return [decision_json(r) for r in page.items], page.meta()


# --- riwayat kill switch --------------------------------------------------------------------

KILL_SQL = (
    "SELECT k.rowid, k.at, k.id, k.scope, k.venue, k.mode, k.action, k.trigger, k.actor"
    " FROM kill_switch_events k WHERE 1 = 1 {cursor} ORDER BY k.at DESC, k.rowid DESC LIMIT ?"
)
_KILL_CURSOR = " AND (k.at, k.rowid) < (?, ?)"


def kill_events(ctx: ProfileContext) -> Result:
    rows, limit = keyset(ctx, "kill", KILL_SQL, fields={}, params=(), clause=_KILL_CURSOR)
    page = paginate("kill", rows, limit=limit, key=_time_key)
    items = [
        {
            "id": str(r[2]),
            "scope": str(r[3]),
            "venue": text(r[4]),
            "mode": str(r[5]),
            "action": str(r[6]),
            "trigger": str(r[7]),
            "actor": str(r[8]),
            "at": iso(str(r[1])),
        }
        for r in page.items
    ]
    return items, page.meta()
