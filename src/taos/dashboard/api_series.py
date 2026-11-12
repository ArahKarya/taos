"""Deret dan agregat API v1 (U1): kurva ekuitas, biaya LLM, dan batas risiko beserta pemakaiannya.

Kurva ekuitas di-downsample di SQLite (per ember waktu, baris TERAKHIR ember itu; nilai tidak
pernah dirata-rata/diinterpolasi). Ember dihitung dengan detik epoch bilangan bulat.
Biaya LLM dijumlah dengan Decimal di Python, tidak pernah `SUM()` SQL (float).
"""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

from taos.dashboard.api_alerts import Equity
from taos.dashboard.api_journal import Json, Result, Row, num
from taos.dashboard.api_overview import day_start, llm_today, open_position_rows, read_equity
from taos.dashboard.apictx import ProfileContext
from taos.dashboard.apijson import dec, iso
from taos.journal.decimal_codec import from_db
from taos.oms.journal import WIB, OmsJournal

MAX_POINTS = 500
RANGES: dict[str, timedelta | None] = {
    "1d": timedelta(days=1),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "all": None,
}
_POINT = "SELECT at, equity, realized, unrealized FROM pnl_snapshots"
_BUCKETED = (
    "SELECT MAX(at), equity, realized, unrealized FROM pnl_snapshots WHERE at >= ?"
    " GROUP BY (CAST(strftime('%s', at) AS INTEGER) - ?) * ? / ? ORDER BY MAX(at)"
)


def _since(ctx: ProfileContext) -> tuple[str, str]:
    name = ctx.query.choice("range", tuple(RANGES), "7d")
    span = RANGES[name]
    return name, (ctx.now - span).isoformat() if span is not None else ""


def _point(row: Row) -> Json:
    return {
        "at": iso(str(row[0])),
        "equity": num(row[1]),
        "realized": num(row[2]),
        "unrealized": num(row[3]),
    }


def _bucketed(ctx: ProfileContext, since: str) -> list[Row]:
    first = ctx.conn.execute(
        f"{_POINT} WHERE at >= ? ORDER BY at, rowid LIMIT 1", (since,)
    ).fetchone()
    last = ctx.conn.execute(f"{_POINT} ORDER BY at DESC, rowid DESC LIMIT 1").fetchone()
    start = datetime.fromisoformat(str(first[0]))
    span_s = max(int((datetime.fromisoformat(str(last[0])) - start).total_seconds()), 1)
    buckets = MAX_POINTS - 2  # + titik pertama dan terakhir
    # Aritmetika bilangan bulat SQLite: ember = (detik sejak awal) * ember / rentang.
    params = (since, int(start.timestamp()), buckets, span_s + 1)
    middle = ctx.conn.execute(_BUCKETED, params).fetchall()
    rows = [first, *middle, last]
    unique: dict[str, Row] = {str(r[0]): r for r in rows}
    return [unique[k] for k in sorted(unique)][:MAX_POINTS]


def equity(ctx: ProfileContext) -> Result:
    name, since = _since(ctx)
    count = int(
        ctx.conn.execute("SELECT COUNT(*) FROM pnl_snapshots WHERE at >= ?", (since,)).fetchone()[0]
    )
    if count <= MAX_POINTS:
        rows = ctx.conn.execute(f"{_POINT} WHERE at >= ? ORDER BY at, rowid", (since,)).fetchall()
    else:
        rows = _bucketed(ctx, since)
    data = {
        "range": name,
        "points": [_point(r) for r in rows],
        "source_points": count,
        "downsampled": count > MAX_POINTS,
    }
    return data, {}


# --- biaya LLM ------------------------------------------------------------------------------


def _group(rows: list[Row], index: int) -> list[Json]:
    totals: dict[str, list[Decimal | int]] = defaultdict(lambda: [Decimal(0), 0, 0, 0])
    for row in rows:
        entry = totals[str(row[index])]
        entry[0] = Decimal(entry[0]) + from_db(str(row[5]))
        entry[1] = int(entry[1]) + 1
        entry[2] = int(entry[2]) + int(str(row[3]))
        entry[3] = int(entry[3]) + int(str(row[4]))
    return [
        {
            "key": k,
            "cost_usd": dec(Decimal(v[0])),
            "calls": int(v[1]),
            "input_tokens": int(v[2]),
            "output_tokens": int(v[3]),
        }
        for k, v in sorted(totals.items())
    ]


def _wib_day(at: object) -> str:
    return (datetime.fromisoformat(str(at)) + WIB).date().isoformat()


def llm_costs(ctx: ProfileContext) -> Result:
    name, since = _since(ctx)
    rows = ctx.conn.execute(
        "SELECT at, model, task, input_tokens, output_tokens, cost_usd FROM llm_costs"
        " WHERE at >= ? ORDER BY at",
        (since,),
    ).fetchall()
    by_day = [
        {"day": g["key"], "cost_usd": g["cost_usd"], "calls": g["calls"]}
        for g in _group([(_wib_day(r[0]), *r[1:]) for r in rows], 0)
    ]
    by_model = [{"model": g.pop("key"), **g} for g in _group(rows, 1)]
    by_task = [
        {"task": g["key"], "cost_usd": g["cost_usd"], "calls": g["calls"]} for g in _group(rows, 2)
    ]
    today = llm_today(ctx, read_equity(ctx.conn, ctx.now).value)
    data = {
        "range": name,
        "total_usd": dec(sum((from_db(str(r[5])) for r in rows), Decimal(0))),
        "calls": len(rows),
        "budget_today_usd": dec(today.budget),
        "spent_today_usd": dec(today.spent),
        "by_day": by_day,
        "by_model": by_model,
        "by_task": by_task,
    }
    return data, {}


# --- batas risiko ---------------------------------------------------------------------------

# kunci RiskConfig -> (pemeriksaan, satuan)
LIMITS: dict[str, tuple[str | None, str]] = {
    "max_order_pct": ("R8", "pct"),
    "max_micro_order_usd": ("R8", "usd"),
    "max_micro_order_quote": ("R8", "quote"),
    "max_asset_exposure_pct": ("R9", "pct"),
    "micro_asset_exposure_pct": ("R9", "pct"),
    "max_gross_exposure_pct": ("R10", "pct"),
    "max_gross_exposure_perp_pct": ("R10", "pct"),
    "max_leverage": ("R11", "x"),
    "liquidation_atr_mult": ("R12", "x"),
    "max_book_share_pct": ("R13", "pct"),
    "max_orders_per_minute": ("R14", "count"),
    "max_orders_per_day": ("R14", "count"),
    "daily_loss_pct": ("R15", "pct"),
    "max_drawdown_pct": ("R16", "pct"),
    "require_stop_loss": ("R18", "bool"),
    "min_stop_atr_mult": ("R18", "x"),
    "stop_attach_timeout_s": ("R18", "s"),
    "max_risk_per_trade_pct": ("R19", "pct"),
    "max_price_age_s": ("R4", "s"),
    "reconcile_kill_after_s": ("R5", "s"),
    "max_price_deviation_pct": ("R7", "pct"),
    "transient_cooldown_s": ("COOLDOWN", "s"),
    "emergency_slippage_pct": (None, "pct"),
}
_NEEDS_PRICES = "Needs live prices; the daemon enforces this limit."
_PRICED = {
    "max_order_pct",
    "max_asset_exposure_pct",
    "micro_asset_exposure_pct",
    "max_gross_exposure_pct",
    "max_gross_exposure_perp_pct",
    "max_risk_per_trade_pct",
    "max_book_share_pct",
    "max_price_deviation_pct",
    "liquidation_atr_mult",
}


def _value_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return dec(value)
    return str(value)


def _usage(ctx: ProfileContext, eq: Equity) -> dict[str, str | None]:
    journal = OmsJournal(ctx.conn)
    leverages = [from_db(str(r[7])) for r in open_position_rows(ctx) if r[7] is not None]
    return {
        "daily_loss_pct": dec(eq.loss_today_pct),
        "max_drawdown_pct": dec(eq.drawdown_pct),
        "max_orders_per_day": str(journal.count_opening_orders_since(day_start(ctx.now))),
        "max_orders_per_minute": str(
            journal.count_opening_orders_since(ctx.now - timedelta(minutes=1))
        ),
        "max_leverage": dec(max(leverages)) if leverages else None,
    }


def _limit_rows(ctx: ProfileContext, usage: dict[str, str | None]) -> list[Json]:
    config = ctx.config.risk
    rows: list[Json] = []
    for key in type(config).model_fields:
        if key == "allowlist":
            continue
        check, unit = LIMITS.get(key, (None, "value"))
        note = _NEEDS_PRICES if key in _PRICED else None
        rows.append(
            {
                "key": key,
                "check": check,
                "value": _value_text(getattr(config, key)),
                "unit": unit,
                "used": usage.get(key),
                "note": note,
                "note_code": "needs_live_prices" if note else None,
            }
        )
    return rows


def risk(ctx: ProfileContext) -> Result:
    eq = read_equity(ctx.conn, ctx.now)
    llm = llm_today(ctx, eq.value)
    rows = _limit_rows(ctx, _usage(ctx, eq))
    rows.append(
        {
            "key": "llm_budget_today_usd",
            "check": "R17",
            "value": dec(llm.budget),
            "unit": "usd",
            "used": dec(llm.spent),
            "note": None,
            "note_code": None,
        }
    )
    found = ctx.conn.execute(
        "SELECT config_hash FROM risk_decisions ORDER BY decided_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    data = {
        "limits": rows,
        "allowlist": {v: list(s) for v, s in sorted(ctx.config.risk.allowlist.items())},
        "config_hash": str(found[0]) if found else None,
    }
    return data, {}
