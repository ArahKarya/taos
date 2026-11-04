"""Pemeriksaan Risk Engine R1-R19 (PRD 8.2) sebagai fungsi murni.

Tiap pemeriksaan menerima `CheckContext` dan mengembalikan `CheckResult` berisi nilai, batas, dan
kategori (`policy`/`transient`). Pemeriksaan yang tidak berlaku untuk jenis intent tertentu
(mis. R8 untuk order pengurang risiko) mengembalikan hasil lulus dengan `applicable=False`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from taos.domain.rounding import validate_order
from taos.domain.types import OrderIntent, PriceQuote
from taos.risk.snapshot import RiskLimits, RiskSnapshot

Category = Literal["policy", "transient"]
IntentKind = Literal["opening", "reducing_agent", "reducing_trusted"]

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_INFINITE = Decimal("Infinity")
_LIQUIDITY_BAND_PCT = Decimal(1)
_MICRO_NOTIONAL_FLOOR = Decimal("1.25")
_NO_NATIVE_STOP_ORDER_PCT = Decimal(1)
_ROUND_TRIP_FEES = 2


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    category: Category
    value: str = ""
    limit: str = ""
    detail: str = ""
    applicable: bool = True
    trips_kill: bool = False  # R15/R16 tersentuh: OMS mengaktifkan kill switch (PRD 8.3)


@dataclass(frozen=True)
class CheckContext:
    intent: OrderIntent
    snap: RiskSnapshot
    limits: RiskLimits
    kind: IntentKind

    @property
    def quote(self) -> PriceQuote | None:
        return self.snap.quotes.get(self.intent.symbol)

    @property
    def mid(self) -> Decimal | None:
        quote = self.quote
        return quote.mid if quote else None

    @property
    def entry_price(self) -> Decimal | None:
        """Harga acuan intent: harga limit, atau sisi book yang akan diambil."""
        if self.intent.limit_price is not None:
            return self.intent.limit_price
        quote = self.quote
        if quote is None:
            return None
        return quote.ask if self.intent.side == "buy" else quote.bid

    @property
    def notional(self) -> Decimal | None:
        price = self.entry_price
        return self.intent.qty * price if price is not None else None


Check = Callable[[CheckContext], CheckResult]


def classify(intent: OrderIntent) -> IntentKind:
    if not intent.reduce_only:
        return "opening"
    return "reducing_trusted" if intent.origin in {"operator", "guardian"} else "reducing_agent"


def _fmt(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return "inf" if value.is_infinite() else format(value.normalize(), "f")


def _pct(part: Decimal, whole: Decimal) -> Decimal:
    return part / whole * _HUNDRED if whole > 0 else _INFINITE


def _ok(
    name: str, category: Category, *, value: str = "", limit: str = "", detail: str = ""
) -> CheckResult:
    return CheckResult(name, True, category, value, limit, detail)


def _fail(
    name: str, category: Category, detail: str, *, value: str = "", limit: str = ""
) -> CheckResult:
    return CheckResult(name, False, category, value, limit, detail)


def _skip(name: str, category: Category, reason: str) -> CheckResult:
    return CheckResult(name, True, category, detail=reason, applicable=False)


def _bounded(
    name: str, category: Category, value: Decimal | None, limit: Decimal, what: str
) -> CheckResult:
    shown, cap = _fmt(value), _fmt(limit)
    if value is None:
        return _fail(name, category, f"{what}: cannot be computed (missing price)", limit=cap)
    if value > limit:
        return _fail(name, category, f"{what} {shown} exceeds {cap}", value=shown, limit=cap)
    return _ok(name, category, value=shown, limit=cap)


# --- kewarasan dan status ------------------------------------------------------------------


def check_sanity(ctx: CheckContext) -> CheckResult:
    """Pengurang risiko: posisi ada, sisi berlawanan, qty tidak melebihi posisi (FR-RISK-07)."""
    if ctx.kind == "opening":
        return _skip("SANITY", "policy", "opening order")
    position = ctx.snap.position(ctx.intent.venue, ctx.intent.symbol)
    if position is None:
        return _fail("SANITY", "policy", "no open position to reduce")
    closing_side = "sell" if position.qty > 0 else "buy"
    if ctx.intent.side != closing_side:
        return _fail("SANITY", "policy", f"side must be {closing_side} to reduce this position")
    held = abs(position.qty)
    return _bounded("SANITY", "policy", ctx.intent.qty, held, "qty vs position held")


def check_r1_kill_switch(ctx: CheckContext) -> CheckResult:
    mode = ctx.snap.kill.active_for(ctx.intent.venue)
    if mode is None:
        return _ok("R1", "policy", value="off")
    if ctx.kind != "opening":
        return _ok("R1", "policy", value=mode, detail="risk-reducing order allowed under kill")
    return _fail("R1", "policy", f"kill switch ({mode}) is active", value=mode, limit="off")


def check_cooldown(ctx: CheckContext) -> CheckResult:
    until = ctx.snap.cooldown_until
    if ctx.kind == "reducing_trusted":
        return _skip("COOLDOWN", "transient", "operator/guardian order")
    if until is None or ctx.snap.now >= until:
        return _ok("COOLDOWN", "transient")
    return _fail("COOLDOWN", "transient", f"cooling down until {until.isoformat()}")


def check_r2_mode(ctx: CheckContext) -> CheckResult:
    kind = ctx.snap.venue_kinds.get(ctx.intent.venue)
    if kind is None:
        return _fail("R2", "policy", f"unknown venue {ctx.intent.venue}")
    if ctx.snap.mode == "paper" and kind != "paper":
        return _fail("R2", "policy", "paper mode only trades on paper venues", value=kind)
    if ctx.snap.mode in {"live", "live_micro"} and kind == "paper":
        return _fail("R2", "policy", f"{ctx.snap.mode} mode cannot use a paper venue")
    return _ok("R2", "policy", value=f"{ctx.snap.mode}/{kind}")


def check_r3_allowlist(ctx: CheckContext) -> CheckResult:
    allowed = ctx.limits.config.allowlist.get(ctx.intent.venue, ())
    if ctx.intent.symbol in allowed:
        return _ok("R3", "policy", value=ctx.intent.symbol)
    return _fail(
        "R3", "policy", f"{ctx.intent.symbol} on {ctx.intent.venue} is not on the allowlist"
    )


def check_r4_freshness(ctx: CheckContext) -> CheckResult:
    if ctx.kind == "reducing_trusted":
        return _skip("R4", "transient", "operator/guardian order (FR-RISK-07)")
    quote = ctx.quote
    limit = Decimal(ctx.limits.config.max_price_age_s)
    if quote is None:
        return _fail("R4", "transient", "no price data", limit=_fmt(limit))
    age = Decimal(str(quote.age(ctx.snap.now).total_seconds()))
    return _bounded("R4", "transient", age, limit, "price age (s)")


def check_r5_reconciliation(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R5", "transient", "not applied to risk-reducing orders")
    if ctx.snap.reconciliation_ok.get(ctx.intent.venue, False):
        return _ok("R5", "transient")
    return _fail("R5", "transient", "venue reconciliation is not healthy")


def check_r6_validity(ctx: CheckContext) -> CheckResult:
    rules = ctx.snap.market_rules.get(ctx.intent.symbol)
    if rules is None:
        return _fail("R6", "policy", f"no market rules for {ctx.intent.symbol}")
    reference = ctx.entry_price or Decimal(1)
    problems = validate_order(ctx.intent, rules, reference_price=reference)
    if problems:
        return _fail("R6", "policy", "; ".join(problems))
    return _ok("R6", "policy")


def check_r7_price_deviation(ctx: CheckContext) -> CheckResult:
    if ctx.kind == "reducing_trusted":
        return _skip("R7", "transient", "operator/guardian order (FR-RISK-07)")
    config = ctx.limits.config
    limit = (
        config.emergency_slippage_pct
        if ctx.kind == "reducing_agent"
        else config.max_price_deviation_pct
    )
    mid = ctx.mid
    if mid is None:
        return _fail("R7", "transient", "no mid price", limit=_fmt(limit))
    return _bounded("R7", "transient", _adverse_deviation_pct(ctx, mid), limit, "price deviation %")


def _adverse_deviation_pct(ctx: CheckContext, mid: Decimal) -> Decimal:
    intent = ctx.intent
    sign = 1 if intent.side == "buy" else -1
    if intent.limit_price is not None:
        return max(_ZERO, _pct((intent.limit_price - mid) * sign, mid))
    book = ctx.snap.books.get(intent.symbol)
    if book is None:
        return _INFINITE
    levels = book.asks if intent.side == "buy" else book.bids
    remaining, cost = intent.qty, _ZERO
    for price, available in levels:
        take = min(available, remaining)
        cost += take * price
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        return _INFINITE  # kedalaman book tidak cukup untuk estimasi
    average = cost / intent.qty
    return max(_ZERO, _pct((average - mid) * sign, mid))


# --- ukuran dan eksposur -------------------------------------------------------------------


def check_r8_order_size(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R8", "policy", "not applied to risk-reducing orders")
    config, snap = ctx.limits.config, ctx.snap
    order_pct = config.max_order_pct
    capabilities = snap.capabilities.get(ctx.intent.venue)
    if capabilities is None or not capabilities.native_stop:
        order_pct = min(order_pct, _NO_NATIVE_STOP_ORDER_PCT)
    allowed = snap.equity * order_pct / _HUNDRED
    if snap.mode == "live_micro":
        rules = snap.market_rules.get(ctx.intent.symbol)
        floor = rules.min_notional * _MICRO_NOTIONAL_FLOOR if rules else _ZERO
        allowed = min(max(allowed, floor), config.max_micro_order_usd)
    return _bounded("R8", "policy", ctx.notional, allowed, "order notional")


def committed_exposure(snap: RiskSnapshot, symbol: str | None = None) -> Decimal:
    """Eksposur seolah semua order penambah posisi aktif/in-flight sudah terisi (8.1)."""
    total = _ZERO
    for position in snap.positions:
        if symbol is not None and position.symbol != symbol:
            continue
        quote = snap.quotes.get(position.symbol)
        price = quote.mid if quote else position.avg_entry
        total += position.notional(price)
    for order in snap.active_orders:
        if order.reduce_only or (symbol is not None and order.symbol != symbol):
            continue
        total += order.remaining_qty * order.price
    return total


def check_r9_asset_exposure(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R9", "policy", "not applied to risk-reducing orders")
    config = ctx.limits.config
    pct = (
        config.micro_asset_exposure_pct
        if ctx.snap.mode == "live_micro"
        else config.max_asset_exposure_pct
    )
    notional = ctx.notional
    after = None if notional is None else committed_exposure(ctx.snap, ctx.intent.symbol) + notional
    allowed = ctx.snap.equity * pct / _HUNDRED
    return _bounded("R9", "policy", after, allowed, "committed asset exposure")


def check_r10_gross_exposure(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R10", "policy", "not applied to risk-reducing orders")
    notional = ctx.notional
    after = None if notional is None else committed_exposure(ctx.snap) + notional
    allowed = ctx.snap.equity * ctx.limits.config.max_gross_exposure_pct / _HUNDRED
    return _bounded("R10", "policy", after, allowed, "committed gross exposure")


def check_r11_leverage(ctx: CheckContext) -> CheckResult:
    del ctx
    return _skip("R11", "policy", "spot: no leverage (perps in F6)")


def check_r12_liquidation(ctx: CheckContext) -> CheckResult:
    del ctx
    return _skip("R12", "policy", "spot: no liquidation (perps in F6)")


def check_r13_liquidity(ctx: CheckContext) -> CheckResult:
    if ctx.kind == "reducing_trusted":
        return _skip("R13", "transient", "operator/guardian order (FR-RISK-07)")
    book = ctx.snap.books.get(ctx.intent.symbol)
    share = ctx.limits.config.max_book_share_pct
    if book is None:
        return _fail("R13", "transient", "no order book", limit=_fmt(share))
    depth = book.depth_within(_LIQUIDITY_BAND_PCT, ctx.intent.side)
    return _bounded("R13", "transient", _pct(ctx.intent.qty, depth), share, "share of book depth %")


def check_r14_rate(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R14", "policy", "not applied to risk-reducing orders")
    config, snap = ctx.limits.config, ctx.snap
    if snap.orders_last_minute >= config.max_orders_per_minute:
        return _fail(
            "R14",
            "policy",
            "order rate per minute exceeded",
            value=str(snap.orders_last_minute),
            limit=str(config.max_orders_per_minute),
        )
    if snap.orders_today >= config.max_orders_per_day:
        return _fail(
            "R14",
            "policy",
            "order rate per day exceeded",
            value=str(snap.orders_today),
            limit=str(config.max_orders_per_day),
        )
    return _ok("R14", "policy", value=f"{snap.orders_last_minute}/min, {snap.orders_today}/day")


def daily_loss_pct(snap: RiskSnapshot) -> Decimal:
    return _pct(snap.day_start_equity - snap.equity, snap.day_start_equity)


def drawdown_pct(snap: RiskSnapshot) -> Decimal:
    return _pct(snap.peak_equity - snap.equity, snap.peak_equity)


def _kill_limit(
    ctx: CheckContext, name: str, value: Decimal, limit: Decimal, what: str
) -> CheckResult:
    result = _bounded(name, "policy", value, limit, what)
    if result.passed:
        return result
    # Batas tersentuh selalu memicu kill switch; order pengurang risiko tetap diizinkan.
    passed = ctx.kind != "opening"
    detail = "limit hit; risk-reducing order still allowed" if passed else result.detail
    return CheckResult(name, passed, "policy", result.value, result.limit, detail, trips_kill=True)


def check_r15_daily_loss(ctx: CheckContext) -> CheckResult:
    limit = ctx.limits.config.daily_loss_pct
    return _kill_limit(ctx, "R15", daily_loss_pct(ctx.snap), limit, "daily loss %")


def check_r16_drawdown(ctx: CheckContext) -> CheckResult:
    limit = ctx.limits.config.max_drawdown_pct
    return _kill_limit(ctx, "R16", drawdown_pct(ctx.snap), limit, "drawdown from peak %")


def check_r17_llm_budget(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R17", "policy", "not applied to risk-reducing orders")
    snap = ctx.snap
    budget = ctx.limits.llm_budget(snap.mode, snap.equity)
    if snap.llm_unpriced_today and snap.mode != "paper":
        return _fail(
            "R17", "policy", "LLM usage without pricing today; set llm.pricing", limit=_fmt(budget)
        )
    return _bounded("R17", "policy", snap.llm_cost_today, budget, "LLM cost today (USD)")


# --- stop dan rugi per trade ---------------------------------------------------------------


def check_r18_stop_loss(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R18", "policy", "not applied to risk-reducing orders")
    stop = ctx.intent.attached_stop_loss
    if stop is None:
        if ctx.limits.config.require_stop_loss:
            return _fail("R18", "policy", "position-opening order needs attached_stop_loss")
        return _ok("R18", "policy", detail="stop not required by profile")
    problem = _stop_placement_problem(ctx, stop)
    if problem is not None:
        return _fail("R18", "policy", problem, value=_fmt(stop))
    return _stop_distance(ctx, stop)


def _stop_placement_problem(ctx: CheckContext, stop: Decimal) -> str | None:
    """Stop harus di sisi yang benar dari entry dan di luar spread saat ini."""
    entry, quote = ctx.entry_price, ctx.quote
    if entry is None or quote is None:
        return "cannot verify stop without a price"
    buying = ctx.intent.side == "buy"
    if (buying and stop >= entry) or (not buying and stop <= entry):
        return "stop is on the wrong side of entry"
    if (buying and stop >= quote.bid) or (not buying and stop <= quote.ask):
        return "stop is inside the current spread"
    return None


def _stop_distance(ctx: CheckContext, stop: Decimal) -> CheckResult:
    atr = ctx.snap.atr.get(ctx.intent.symbol)
    entry = ctx.entry_price
    if atr is None or entry is None:
        return _fail("R18", "policy", "no ATR available to check stop distance")
    minimum = atr * ctx.limits.config.min_stop_atr_mult
    distance = abs(entry - stop)
    if distance < minimum:
        return _fail(
            "R18",
            "policy",
            "stop is closer than min_stop_atr_mult x ATR",
            value=_fmt(distance),
            limit=_fmt(minimum),
        )
    return _ok("R18", "policy", value=_fmt(distance), limit=_fmt(minimum))


def check_r19_risk_per_trade(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R19", "policy", "not applied to risk-reducing orders")
    stop, entry, notional = ctx.intent.attached_stop_loss, ctx.entry_price, ctx.notional
    allowed = ctx.snap.equity * ctx.limits.config.max_risk_per_trade_pct / _HUNDRED
    if stop is None or entry is None or notional is None:
        # Tanpa stop, rugi per trade tidak terbatas: tolak (invarian 8.4 nomor 6).
        return _fail("R19", "policy", "loss at stop cannot be bounded", limit=_fmt(allowed))
    loss = ctx.intent.qty * abs(entry - stop) + notional * ctx.snap.fee_rate * _ROUND_TRIP_FEES
    return _bounded("R19", "policy", loss, allowed, "loss at stop incl. fees")


# Urutan PRD 8.2; nama dipakai untuk mencatat exception sebagai kegagalan pemeriksaan itu.
CHECKS: tuple[tuple[str, Check], ...] = (
    ("SANITY", check_sanity),
    ("R1", check_r1_kill_switch),
    ("COOLDOWN", check_cooldown),
    ("R2", check_r2_mode),
    ("R3", check_r3_allowlist),
    ("R4", check_r4_freshness),
    ("R5", check_r5_reconciliation),
    ("R6", check_r6_validity),
    ("R7", check_r7_price_deviation),
    ("R8", check_r8_order_size),
    ("R9", check_r9_asset_exposure),
    ("R10", check_r10_gross_exposure),
    ("R11", check_r11_leverage),
    ("R12", check_r12_liquidation),
    ("R13", check_r13_liquidity),
    ("R14", check_r14_rate),
    ("R15", check_r15_daily_loss),
    ("R16", check_r16_drawdown),
    ("R17", check_r17_llm_budget),
    ("R18", check_r18_stop_loss),
    ("R19", check_r19_risk_per_trade),
)
CATEGORIES: dict[str, Category] = {
    "SANITY": "policy",
    "R1": "policy",
    "COOLDOWN": "transient",
    "R2": "policy",
    "R3": "policy",
    "R4": "transient",
    "R5": "transient",
    "R6": "policy",
    "R7": "transient",
    "R8": "policy",
    "R9": "policy",
    "R10": "policy",
    "R11": "policy",
    "R12": "policy",
    "R13": "transient",
    "R14": "policy",
    "R15": "policy",
    "R16": "policy",
    "R17": "policy",
    "R18": "policy",
    "R19": "policy",
}
