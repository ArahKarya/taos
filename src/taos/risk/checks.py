"""Pemeriksaan Risk Engine R1-R19 (PRD 8.2) sebagai fungsi murni.

Tiap pemeriksaan menerima `CheckContext` dan mengembalikan `CheckResult` berisi nilai, batas, dan
kategori (`policy`/`transient`). Pemeriksaan yang tidak berlaku untuk jenis intent tertentu
(mis. R8 untuk order pengurang risiko) mengembalikan hasil lulus dengan `applicable=False`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from taos.config.schema import MICRO_NOTIONAL_FLOOR
from taos.domain.perps import liquidation_price
from taos.domain.rounding import validate_order
from taos.domain.types import OrderIntent, Position, PriceQuote
from taos.risk.snapshot import RiskLimits, RiskSnapshot

Category = Literal["policy", "transient"]
IntentKind = Literal["opening", "reducing_agent", "reducing_trusted"]

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_ONE = Decimal(1)
_HOURS_PER_DAY = Decimal(24)
_INFINITE = Decimal("Infinity")
_LIQUIDITY_BAND_PCT = Decimal(1)
_NO_NATIVE_STOP_ORDER_PCT = Decimal(1)
_ROUND_TRIP_FEES = 2
_CLOCK_SKEW_S = Decimal(2)
_TRIGGER_TYPES: frozenset[str] = frozenset({"stop_market", "take_profit_market"})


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
    def entry_high(self) -> Decimal | None:
        """Harga fill tertinggi yang masuk akal: dipakai untuk notional dan rugi jual."""
        return self._entry_bounds()[1]

    @property
    def entry_low(self) -> Decimal | None:
        """Harga fill terendah yang masuk akal: dipakai untuk sisi stop beli dan rugi beli."""
        return self._entry_bounds()[0]

    @property
    def entry_price(self) -> Decimal | None:
        """Harga acuan untuk validasi notional minimum (R6)."""
        return self.entry_high

    @property
    def notional(self) -> Decimal | None:
        price = self.entry_high
        return self.intent.qty * price if price is not None else None

    def _entry_bounds(self) -> tuple[Decimal | None, Decimal | None]:
        """Rentang harga fill (rendah, tinggi) menurut tipe order; None jika tak bisa diketahui.

        Order trigger (stop/take-profit) dinilai di harga trigger, bukan quote saat ini, karena di
        situlah order itu akan terisi (review silang B15).
        """
        intent, quote = self.intent, self.quote
        touch = None if quote is None else (quote.ask if intent.side == "buy" else quote.bid)
        if intent.type == "market":
            return touch, touch
        if intent.type == "limit":
            return _limit_bounds(intent, touch)
        if intent.type == "stop_limit" and intent.limit_price and intent.trigger_price:
            prices = (intent.limit_price, intent.trigger_price)
            return min(prices), max(prices)
        if intent.type == "stop_market":
            return _stop_market_bounds(intent, touch)
        trigger = intent.trigger_price  # take_profit_market
        return trigger, trigger


def _limit_bounds(
    intent: OrderIntent, touch: Decimal | None
) -> tuple[Decimal | None, Decimal | None]:
    """Limit yang langsung tereksekusi terisi di harga yang lebih baik dari limit."""
    limit = intent.limit_price
    if limit is None:
        return None, None
    better = touch if touch is not None else limit
    return (min(limit, better), limit) if intent.side == "buy" else (limit, max(limit, better))


def _stop_market_bounds(
    intent: OrderIntent, touch: Decimal | None
) -> tuple[Decimal | None, Decimal | None]:
    """Stop market bisa gap melewati trigger: beli lebih mahal, jual lebih murah."""
    trigger = intent.trigger_price
    if trigger is None:
        return None, None
    if intent.side == "buy":
        return trigger, trigger if touch is None else max(trigger, touch)
    return (trigger if touch is None else min(trigger, touch)), trigger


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
    # Order pengurang yang sudah aktif ikut dihitung, agar dua penutupan tidak membalik posisi.
    pending = sum(
        (
            o.remaining_qty
            for o in ctx.snap.active_orders
            if o.reduce_only
            and o.venue == ctx.intent.venue
            and o.symbol == ctx.intent.symbol
            and o.side == closing_side
        ),
        _ZERO,
    )
    capacity = abs(position.qty) - pending
    return _bounded("SANITY", "policy", ctx.intent.qty, capacity, "qty vs position not yet covered")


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
    if age < -_CLOCK_SKEW_S:
        return _fail(
            "R4",
            "transient",
            "price timestamp is in the future (clock skew?)",
            value=_fmt(age),
            limit=_fmt(limit),
        )
    return _bounded("R4", "transient", age, limit, "price age (s)")


def _book_problem(ctx: CheckContext) -> str | None:
    """Book wajib ada dan segar untuk keputusan berbasis kedalaman (R7 market, R13)."""
    book = ctx.snap.books.get(ctx.intent.symbol)
    if book is None:
        return "no order book"
    age = Decimal(str((ctx.snap.now - book.source_ts).total_seconds()))
    if age > Decimal(ctx.limits.config.max_price_age_s) or age < -_CLOCK_SKEW_S:
        return f"order book is stale ({_fmt(age)}s old)"
    return None


def check_r5_reconciliation(ctx: CheckContext) -> CheckResult:
    if ctx.kind != "opening":
        return _skip("R5", "transient", "not applied to risk-reducing orders")
    pending = ctx.snap.pending_tx_fees.get(ctx.intent.venue, 0)
    if pending:  # B56: PnL venue belum memuat fee on-chain yang sudah terbayar
        return _fail("R5", "transient", f"unbooked transaction fee pending ({pending})")
    if ctx.snap.reconciliation_ok.get(ctx.intent.venue, False):
        return _ok("R5", "transient")
    return _fail("R5", "transient", "venue reconciliation is not healthy")


def check_r6_validity(ctx: CheckContext) -> CheckResult:
    rules = ctx.snap.market_rules.get(ctx.intent.symbol)
    if rules is None:
        return _fail("R6", "policy", f"no market rules for {ctx.intent.symbol}")
    reference = ctx.entry_price or Decimal(1)
    problems = list(validate_order(ctx.intent, rules, reference_price=reference))
    market = ctx.snap.venue_markets.get(ctx.intent.venue, "spot")
    if market == "spot" and ctx.intent.side == "sell" and not ctx.intent.reduce_only:
        problems.append("spot venues cannot open a short; a sell must be reduce_only")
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
    if ctx.intent.type in _TRIGGER_TYPES:
        # Order trigger belum dieksekusi sekarang; risikonya dinilai di harga trigger (R8-R19).
        return _ok("R7", "transient", detail="trigger order: deviation assessed at trigger")
    if ctx.intent.limit_price is None:
        problem = _book_problem(ctx)
        if problem is not None:
            return _fail("R7", "transient", problem, limit=_fmt(limit))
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
    allowed = snap.equity * config.max_order_pct / _HUNDRED
    if snap.mode == "live_micro":
        cap = ctx.limits.micro_order_cap()
        if cap is None:
            return _fail(
                "R8",
                "policy",
                "live_micro on a non-USD base currency needs risk.max_micro_order_quote"
                " (no FX rate to convert the USD cap): set it in the base currency",
            )
        rules = snap.market_rules.get(ctx.intent.symbol)
        floor = rules.min_notional * MICRO_NOTIONAL_FLOOR if rules else _ZERO
        allowed = min(max(allowed, floor), cap)
    capabilities = snap.capabilities.get(ctx.intent.venue)
    if capabilities is None or not capabilities.native_stop:
        # Diterapkan terakhir: lantai live_micro tidak boleh menaikkan batas venue tanpa
        # stop native.
        allowed = min(allowed, snap.equity * _NO_NATIVE_STOP_ORDER_PCT / _HUNDRED)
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
    config = ctx.limits.config
    # Perps (PRD 8.2): <= 100% notional; spot: 30% ekuitas.
    pct = config.max_gross_exposure_perp_pct if _is_perp(ctx) else config.max_gross_exposure_pct
    allowed = ctx.snap.equity * pct / _HUNDRED
    return _bounded("R10", "policy", after, allowed, "committed gross exposure")


def _is_perp(ctx: CheckContext) -> bool:
    return ctx.snap.venue_markets.get(ctx.intent.venue, "spot") == "perp"


def check_r11_leverage(ctx: CheckContext) -> CheckResult:
    """R11 (B11/B35): leverage order dan leverage efektif kumulatif (notional terikat setelah
    order / ekuitas) <= `risk.max_leverage`. Order pengurang risiko tidak pernah ditahan."""
    leverage = ctx.intent.leverage
    if not _is_perp(ctx):
        if leverage is not None and leverage != 1:
            return _fail("R11", "policy", "spot venues do not support leverage")
        return _skip("R11", "policy", "spot: no leverage")
    if ctx.kind != "opening":
        # Penutupan operator/guardian tetap jalan walau batas leverage diperketat (review #112).
        return _skip("R11", "policy", "risk-reducing order")
    limit = ctx.limits.config.max_leverage
    problem = _order_leverage_problem(ctx, limit)
    if problem is not None:
        return problem
    notional = ctx.notional
    if notional is None or ctx.snap.equity <= 0:
        return _fail("R11", "policy", "effective leverage cannot be valued")
    effective = (committed_exposure(ctx.snap) + notional) / ctx.snap.equity
    return _bounded("R11", "policy", effective, limit, "effective leverage")


def _order_leverage_problem(ctx: CheckContext, limit: Decimal) -> CheckResult | None:
    leverage = ctx.intent.leverage
    held = _same_side_position(ctx)
    if held is not None and held.leverage is not None and leverage not in {None, held.leverage}:
        return _fail("R11", "policy", f"leverage {_fmt(leverage)} differs from the open position "
                     f"({_fmt(held.leverage)})")  # fmt: skip
    effective_order = _order_leverage(ctx)
    if effective_order > limit:
        return _fail("R11", "policy", f"order leverage {_fmt(effective_order)} exceeds "
                     f"{_fmt(limit)}", value=_fmt(effective_order), limit=_fmt(limit))  # fmt: skip
    return None


def _same_side_position(ctx: CheckContext) -> Position | None:
    position = ctx.snap.position(ctx.intent.venue, ctx.intent.symbol)
    if position is None:
        return None
    long = ctx.intent.side == "buy"
    return position if (position.qty > 0) == long else None


def _order_leverage(ctx: CheckContext) -> Decimal:
    """Leverage yang akan dipakai venue: dari order, atau dari posisi searah yang terbuka."""
    if ctx.intent.leverage is not None:
        return ctx.intent.leverage
    held = _same_side_position(ctx)
    return held.leverage if held is not None and held.leverage is not None else _ONE


def check_r12_liquidation(ctx: CheckContext) -> CheckResult:
    """R12: jarak entry ke harga likuidasi >= `liquidation_atr_mult` x ATR harian, dan stop
    harus tersentuh sebelum likuidasi. Dinilai di ujung terburuk rentang harga masuk dan dengan
    rata-rata masuk proyeksi bila menambah posisi searah (review #112)."""
    if not _is_perp(ctx):
        return _skip("R12", "policy", "spot: no liquidation")
    if ctx.kind != "opening":
        return _skip("R12", "policy", "risk-reducing order")
    rules = ctx.snap.market_rules.get(ctx.intent.symbol)
    atr = ctx.snap.atr.get(ctx.intent.symbol)
    low, high = ctx.entry_low, ctx.entry_high
    if low is None or high is None or rules is None or atr is None or atr <= 0:
        return _fail("R12", "transient", "liquidation distance cannot be valued (no price/ATR)")
    long = ctx.intent.side == "buy"
    leverage, mm = _order_leverage(ctx), rules.maintenance_margin
    ends = [(entry, liquidation_price(entry, leverage, long, mm))
            for entry in (_projected_entry(ctx, low), _projected_entry(ctx, high))]  # fmt: skip
    # Stop: long terburuk saat likuidasi tertinggi; short saat likuidasi terendah.
    worst_liq = max(liq for _e, liq in ends) if long else min(liq for _e, liq in ends)
    stop = ctx.intent.attached_stop_loss
    if stop is not None and ((long and stop <= worst_liq) or (not long and stop >= worst_liq)):
        return _fail("R12", "policy", f"stop {_fmt(stop)} is beyond the liquidation price "
                     f"{_fmt(worst_liq)}", value=_fmt(stop), limit=_fmt(worst_liq))  # fmt: skip
    # ATR snapshot berbasis candle 1 jam; ATR harian ~ ATR 1 jam x sqrt(24) (pendekatan).
    required = atr * _HOURS_PER_DAY.sqrt() * ctx.limits.config.liquidation_atr_mult
    distance = min(abs(entry - liq) for entry, liq in ends)
    if distance < required:
        return _fail("R12", "policy", f"liquidation is closer than "
                     f"{_fmt(ctx.limits.config.liquidation_atr_mult)} x daily ATR",
                     value=_fmt(distance), limit=_fmt(required))  # fmt: skip
    return _ok("R12", "policy", value=_fmt(distance), limit=_fmt(required))


def _projected_entry(ctx: CheckContext, entry: Decimal) -> Decimal:
    held = _same_side_position(ctx)
    if held is None:
        return entry
    size = abs(held.qty)
    return (size * held.avg_entry + ctx.intent.qty * entry) / (size + ctx.intent.qty)


def check_r13_liquidity(ctx: CheckContext) -> CheckResult:
    if ctx.kind == "reducing_trusted":
        return _skip("R13", "transient", "operator/guardian order (FR-RISK-07)")
    book = ctx.snap.books.get(ctx.intent.symbol)
    share = ctx.limits.config.max_book_share_pct
    problem = _book_problem(ctx)
    if book is None or problem is not None:
        return _fail("R13", "transient", problem or "no order book", limit=_fmt(share))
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
    shown, cap = _fmt(value), _fmt(limit)
    if not ctx.snap.equity_complete:
        if ctx.kind != "opening":
            return _skip(name, "policy", "equity incomplete; risk-reducing order allowed")
        return _fail(name, "policy", "equity cannot be valued (missing or stale quote)")
    if value < limit:
        return _ok(name, "policy", value=shown, limit=cap)
    # "Tersentuh" (PRD 8.3): batas yang dicapai tepat juga memicu kill switch. Order pengurang
    # risiko tetap diizinkan.
    passed = ctx.kind != "opening"
    detail = (
        "limit hit; risk-reducing order still allowed"
        if passed
        else f"{what} {shown} reached the limit {cap}"
    )
    return CheckResult(name, passed, "policy", shown, cap, detail, trips_kill=True)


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
    if snap.llm_cost_unknown:
        return _fail("R17", "policy", "LLM cost ledger unreadable", limit=_fmt(budget))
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


def _near_entry(ctx: CheckContext) -> Decimal | None:
    """Harga fill yang paling dekat ke stop: terendah untuk beli, tertinggi untuk jual."""
    return ctx.entry_low if ctx.intent.side == "buy" else ctx.entry_high


def _far_entry(ctx: CheckContext) -> Decimal | None:
    """Harga fill yang paling jauh dari stop (rugi terbesar): tertinggi untuk beli."""
    return ctx.entry_high if ctx.intent.side == "buy" else ctx.entry_low


def _stop_placement_problem(ctx: CheckContext, stop: Decimal) -> str | None:
    """Stop harus di sisi yang benar dari SEMUA kemungkinan harga fill dan di luar spread."""
    entry, quote = _near_entry(ctx), ctx.quote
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
    entry = _near_entry(ctx)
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
    stop, entry, notional = ctx.intent.attached_stop_loss, _far_entry(ctx), ctx.notional
    allowed = ctx.snap.equity * ctx.limits.config.max_risk_per_trade_pct / _HUNDRED
    if stop is None or entry is None or notional is None:
        # Tanpa stop, rugi per trade tidak terbatas: tolak (invarian 8.4 nomor 6).
        return _fail("R19", "policy", "loss at stop cannot be bounded", limit=_fmt(allowed))
    loss = ctx.intent.qty * abs(entry - stop) + notional * ctx.snap.fee_rate * _ROUND_TRIP_FEES
    return _bounded("R19", "policy", loss, allowed, "loss at stop incl. fees")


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
