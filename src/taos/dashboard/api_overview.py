"""`/profiles/{p}/overview` (U1): ringkasan control room satu profil plus peringatan.

Semua angka dari journal `mode=ro` dan config; data yang hanya dipegang daemon (quote, transport)
lewat RPC baca-saja. Daemon mati = `market_data.available: false`, bukan angka karangan.
"""

import json
import sqlite3
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

from taos.dashboard import api_journal
from taos.dashboard.api_alerts import AlertInputs, Equity, LlmToday, alerts
from taos.dashboard.api_journal import Json, count_open_orders, open_position_rows
from taos.dashboard.apictx import ProfileContext
from taos.dashboard.apijson import age_s, dec, iso, safe_text
from taos.dashboard.daemon import DaemonReader, DaemonReadError
from taos.dashboard.skills_ro import load_strategies
from taos.journal.decimal_codec import from_db
from taos.oms.journal import WIB, OmsJournal
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import RiskLimits
from taos.runtime import running_pid

_RECON_VENUES = (
    "WITH RECURSIVE v(name) AS (SELECT MIN(venue) FROM reconciliations"
    " UNION ALL SELECT (SELECT MIN(venue) FROM reconciliations WHERE venue > v.name)"
    " FROM v WHERE v.name IS NOT NULL) SELECT name FROM v WHERE name IS NOT NULL"
)
_RECON_LATEST = (
    "SELECT status, diffs_json, at FROM reconciliations WHERE venue = ?"
    " ORDER BY at DESC, rowid DESC LIMIT 1"
)


def day_start(now: datetime) -> datetime:
    """Awal hari trading WIB (batas yang sama dengan R15 dan ledger biaya LLM)."""
    local = now + WIB
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - WIB


def read_equity(conn: sqlite3.Connection, now: datetime) -> Equity:
    row = conn.execute(
        "SELECT equity, realized, unrealized, at FROM pnl_snapshots ORDER BY at DESC, rowid DESC"
        " LIMIT 1"
    ).fetchone()
    if row is None:
        return Equity(None, None, None, None, None, None)
    start, peak = OmsJournal(conn).day_start_and_peak(now)
    values = (from_db(str(v)) for v in row[:3])
    value, realized, unrealized = values
    return Equity(value, str(row[3]), realized, unrealized, start, peak)


def _equity_json(eq: Equity, now: datetime) -> Json:
    pnl = eq.value - eq.day_start if eq.value is not None and eq.day_start is not None else None
    return {
        "value": dec(eq.value),
        "at": iso(eq.at),
        "age_s": age_s(eq.at, now),
        "realized": dec(eq.realized),
        "unrealized": dec(eq.unrealized),
        "day_start": dec(eq.day_start),
        "peak": dec(eq.peak),
        "pnl_today": dec(pnl),
        "drawdown_pct": dec(eq.drawdown_pct),
    }


def reconciliations(ctx: ProfileContext) -> list[Json]:
    venues = [str(r[0]) for r in ctx.conn.execute(_RECON_VENUES).fetchall()]
    found: list[Json] = []
    for venue in venues:  # satu baris per venue lewat idx_reconciliations_venue_at
        status, diffs, at = ctx.conn.execute(_RECON_LATEST, (venue,)).fetchone()
        found.append(
            {
                "venue": venue,
                "status": str(status),
                "at": iso(str(at)),
                "age_s": age_s(str(at), ctx.now),
                "diffs": _count_diffs(diffs),
            }
        )
    return found


def _count_diffs(raw: object) -> int:
    try:
        value = json.loads(str(raw))
    except ValueError:
        return 0
    return len(value) if isinstance(value, list) else 0  # pyright: ignore[reportUnknownArgumentType]


def llm_today(ctx: ProfileContext, equity: Decimal | None) -> LlmToday:
    rows = ctx.conn.execute(
        "SELECT cost_usd, priced, input_tokens, output_tokens FROM llm_costs WHERE at >= ?",
        (day_start(ctx.now).isoformat(),),
    ).fetchall()
    spent = sum((from_db(str(r[0])) for r in rows if r[1]), Decimal(0))
    current = equity if equity is not None else ctx.config.equity_allocation
    budget = RiskLimits.from_config(ctx.config).llm_budget(ctx.config.mode, current)
    return LlmToday(spent, sum(1 for r in rows if not r[1]), budget, calls=len(rows),
                    input_tokens=sum(_tokens(r[2]) for r in rows),
                    output_tokens=sum(_tokens(r[3]) for r in rows))  # fmt: skip


def _tokens(raw: object) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0


def market_data(ctx: ProfileContext, reader: DaemonReader, running: bool) -> Json:
    empty: Json = {"available": False, "venue": None, "transport": None, "quotes": []}
    if not running:
        return {**empty, "reason": "daemon is not running"}
    try:
        result = reader.read(ctx.paths, "market")
    except DaemonReadError as exc:
        return {**empty, "reason": safe_text(exc)}
    return {
        "available": True,
        "reason": None,
        "venue": str(result.get("venue") or "") or None,
        "transport": _transport(result.get("transport")),
        "quotes": [_quote(q, ctx.now) for q in _dicts(result.get("quotes"))],
    }


def _dicts(raw: object) -> list[dict[str, Any]]:
    items = cast("list[object]", raw) if isinstance(raw, list) else []
    return [cast("dict[str, Any]", q) for q in items if isinstance(q, dict)]


def _transport(raw: object) -> Json | None:
    if not isinstance(raw, dict):
        return None
    item = cast("dict[str, object]", raw)
    return {"agent": str(item.get("agent")), "guardian": str(item.get("guardian"))}


def _quote(raw: dict[str, Any], now: datetime) -> Json:
    at = str(raw.get("received_ts") or "") or None
    return {
        "symbol": str(raw.get("symbol")),
        "bid": _decimal_text(raw.get("bid")),
        "ask": _decimal_text(raw.get("ask")),
        "last": _decimal_text(raw.get("last")),
        "at": iso(at),
        "age_s": age_s(at, now) if iso(at) else None,
    }


def _decimal_text(value: object) -> str | None:
    # RPC mengirim Decimal sebagai string; selain string (mis. angka JSON) tidak dipercaya.
    if not isinstance(value, str):
        return None
    try:
        return dec(Decimal(value))
    except ArithmeticError:
        return None


def pending_fees(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT venue, COUNT(*) FROM tx_fees WHERE booked_at IS NULL GROUP BY venue"
    ).fetchall()
    return {str(v): int(n) for v, n in rows}


def _sum(rows: list[tuple[object, ...]], index: int) -> Decimal:
    return sum((from_db(str(r[index])) for r in rows), Decimal(0))


def overview(ctx: ProfileContext, reader: DaemonReader) -> Json:
    eq = read_equity(ctx.conn, ctx.now)
    kill = KillSwitchStore(ctx.conn).state()
    pid = running_pid(ctx.paths)
    rows = open_position_rows(ctx)
    report = load_strategies(ctx.paths.skills)
    llm = llm_today(ctx, eq.value)
    recon = reconciliations(ctx)
    market = market_data(ctx, reader, pid is not None)
    limits = ctx.config.risk
    body: Json = {
        "profile": ctx.name,
        "mode": ctx.config.mode,
        "base_currency": ctx.config.base_currency,
        "venues": venues_json(ctx),
        "equity": _equity_json(eq, ctx.now),
        "realized_pnl_total": dec(_sum(rows, 9)),
        "unrealized_pnl_total": dec(_sum(rows, 10)),
        "daily_loss": {"used_pct": dec(eq.loss_today_pct), "limit_pct": dec(limits.daily_loss_pct)},
        "drawdown": {"used_pct": dec(eq.drawdown_pct), "limit_pct": dec(limits.max_drawdown_pct)},
        "kill_switch": {
            "active": kill.global_mode is not None or bool(kill.venues),
            "global": kill.global_mode,
            "venues": dict(sorted(kill.venues.items())),
        },
        "daemon": {"running": pid is not None, "pid": pid},
        "reconciliation": recon,
        "market_data": market,
        "llm": {
            "spent_today_usd": dec(llm.spent),
            "budget_today_usd": dec(llm.budget),
            "unpriced_calls_today": llm.unpriced,
            "calls_today": llm.calls,
            "input_tokens_today": llm.input_tokens,
            "output_tokens_today": llm.output_tokens,
        },
        "counts": {
            "open_positions": len(rows),
            "open_orders": count_open_orders(ctx),
            "strategies": len(report.runnable()),
        },
    }
    inputs = AlertInputs(
        eq, kill, pid, rows, recon, market, llm, pending_fees(ctx.conn), len(report.errors)
    )
    body["alerts"] = alerts(ctx, inputs)
    return body


def venues_json(ctx: ProfileContext) -> list[Json]:
    return [
        {
            "name": name,
            "type": v.type,
            "market": v.market,
            "exchange": v.exchange,
            "testnet": v.testnet,
        }
        for name, v in sorted(ctx.config.venues.items())
    ]


def _marks(ctx: ProfileContext, market: Json) -> dict[tuple[str, str], tuple[object, object]]:
    """Harga tanda per (venue, simbol): `last` quote daemon yang SEGAR (umur <= R4) dan dari venue
    daemon itu sendiri; selain itu tidak ada tanda (null), tidak pernah ditebak."""
    venue = market.get("venue")
    found: dict[tuple[str, str], tuple[object, object]] = {}
    if not market.get("available") or not isinstance(venue, str):
        return found
    for quote in _dicts(market.get("quotes")):
        age = quote.get("age_s")
        if isinstance(age, int) and age <= ctx.config.risk.max_price_age_s and quote.get("last"):
            found[(venue, str(quote.get("symbol")))] = (quote.get("last"), age)
    return found


def positions(ctx: ProfileContext, reader: DaemonReader) -> tuple[object, dict[str, object]]:
    items, meta = api_journal.positions(ctx)
    marks = _marks(ctx, market_data(ctx, reader, running_pid(ctx.paths) is not None))
    enriched: list[Json] = []
    for item in cast("list[Json]", items):
        mark = marks.get((str(item["venue"]), str(item["symbol"])))
        enriched.append(
            {
                **item,
                "mark_price": mark[0] if mark else None,
                "mark_age_s": mark[1] if mark else None,
            }
        )
    return enriched, meta
