"""Invarian Risk Engine (PRD 8.4 nomor 1-7) dibuktikan dengan property-based test.

Nomor 8 (posisi tanpa stop) bergantung pada OMS dan stop guardian, diuji di F2-5.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from hypothesis import find, given, settings
from hypothesis import strategies as st

from taos.domain.types import OrderIntent
from taos.risk import checks as checks_module
from taos.risk.snapshot import ActiveOrder, KillState, RiskSnapshot
from taos.venues.base import VenueCapabilities
from tests.unit.risk import factory as f

D = Decimal
ENGINE = f.engine()
LIMITS = ENGINE.limits.config

# Sebaran rata per seribu: decimals()/integers() Hypothesis menumpuk di batas rentang.
qtys = st.sampled_from(range(40, 221)).map(lambda n: D(n) / 1000)
# Sell pembuka selalu ditolak di spot (R6), jadi beli lebih sering agar ada yang disetujui.
sides = st.sampled_from(["buy", "buy", "buy", "sell"])
symbols = st.sampled_from(f.SYMBOLS)
origins = st.sampled_from(["agent", "operator", "guardian"])
# Jarak stop dari entry: negatif = sisi salah, kecil = terlalu dekat (di dalam noise ATR).
stop_distances = st.one_of(st.none(), st.decimals(min_value=D(-2), max_value=D(12), places=2))


order_types = st.sampled_from(
    ["market", "market", "limit", "limit", "stop_market", "stop_limit", "take_profit_market"]
)
prices = st.sampled_from(range(9500, 10600)).map(lambda n: D(n) / 100)


@st.composite
def intents(draw: st.DrawFn, *, reduce_only: bool | None = None) -> OrderIntent:
    """Intent di sekitar batas-batas risiko, agar sebagian disetujui dan sebagian ditolak."""
    side = draw(sides)
    kind = draw(order_types)
    limit = draw(prices) if kind in {"limit", "stop_limit"} else None
    # Trigger kadang jauh (1000) agar order trigger yang diukur di quote bisa ketahuan.
    trigger = draw(st.one_of(prices, st.just(D(1000)))) if kind not in {"market", "limit"} else None
    anchor = limit or trigger or (D("100.01") if side == "buy" else D("99.99"))
    distance = draw(stop_distances)
    stop = None
    if distance is not None:
        stop = anchor - distance if side == "buy" else anchor + distance
        stop = stop.quantize(D("0.01")) if stop > 0 else None
    return f.intent(
        symbol=draw(symbols),
        side=side,
        qty=draw(qtys),
        type=kind,
        limit_price=limit,
        trigger_price=trigger,
        attached_stop_loss=stop,
        reduce_only=draw(st.booleans()) if reduce_only is None else reduce_only,
        origin=draw(origins),
    )


@st.composite
def snapshots(draw: st.DrawFn) -> RiskSnapshot:
    # Termasuk umur negatif (timestamp masa depan / jam bergeser).
    age = draw(
        st.one_of(st.floats(min_value=0, max_value=9), st.floats(min_value=-5, max_value=15))
    )
    spread = draw(st.decimals(min_value=D("0.01"), max_value=D("0.5"), places=2))
    held = draw(st.decimals(min_value=D("0.001"), max_value=D(2), places=3))
    return f.snapshot(
        quotes={s: f.quote(s, bid=str(D("100.01") - spread), age_s=age) for s in f.SYMBOLS},
        books={s: f.book(s, depth=str(draw(st.integers(1, 500)))) for s in f.SYMBOLS},
        equity=draw(st.decimals(min_value=D(960), max_value=D(1100), places=2)),
        capabilities={"paper": VenueCapabilities(native_stop=draw(st.booleans()))},
        positions=(f.long_position(str(held)),),
    )


def _fill_bounds(intent: OrderIntent, snap: RiskSnapshot) -> tuple[Decimal, Decimal]:
    """Oracle independen: rentang harga fill (rendah, tinggi) yang mungkin untuk intent ini."""
    quote = snap.quotes[intent.symbol]
    touch = quote.ask if intent.side == "buy" else quote.bid
    candidates = [touch]
    if intent.limit_price is not None:
        candidates.append(intent.limit_price)
    if intent.trigger_price is not None:
        candidates.append(intent.trigger_price)
    if intent.type == "market":
        return touch, touch
    if intent.type == "limit":
        assert intent.limit_price is not None
        return (min(candidates), intent.limit_price) if intent.side == "buy" else (
            intent.limit_price, max(candidates))  # fmt: skip
    trigger_or_limit = [p for p in (intent.limit_price, intent.trigger_price) if p is not None]
    return min(trigger_or_limit + ([touch] if intent.side == "sell" else [])), max(
        trigger_or_limit + ([touch] if intent.side == "buy" else []))  # fmt: skip


def _worst_notional(intent: OrderIntent, snap: RiskSnapshot) -> Decimal:
    return intent.qty * _fill_bounds(intent, snap)[1]


def _exposure(snap: RiskSnapshot, orders: list[tuple[str, Decimal]], symbol: str | None) -> Decimal:
    """Eksposur dihitung ulang tanpa memakai kode engine: posisi + notional terburuk order."""
    total = sum(
        (abs(p.qty) * snap.quotes[p.symbol].mid for p in snap.positions
         if symbol is None or p.symbol == symbol),
        D(0),
    )  # fmt: skip
    return total + sum((n for s, n in orders if symbol is None or s == symbol), D(0))


def test_generators_are_not_vacuous() -> None:
    """Invarian 1 dan 6 hanya bermakna jika sebagian intent acak benar-benar disetujui."""
    approved = find(intents(reduce_only=False), lambda i: ENGINE.evaluate(i, f.snapshot()).approved)
    rejected = find(
        intents(reduce_only=False), lambda i: not ENGINE.evaluate(i, f.snapshot()).approved
    )

    assert ENGINE.evaluate(approved, f.snapshot()).approved
    assert not ENGINE.evaluate(rejected, f.snapshot()).approved


# 1. Urutan intent apa pun tidak membuat committed exposure melewati R9/R10 ------------------


@settings(max_examples=150, deadline=None)
@given(st.lists(intents(reduce_only=False), max_size=40))
def test_invariant_1_committed_exposure_never_exceeds_limits(sequence: list[OrderIntent]) -> None:
    snap = f.snapshot(positions=(f.long_position("0.3"),))
    approved: list[tuple[str, Decimal]] = []
    for intent in sequence:
        if ENGINE.evaluate(intent, snap).approved:
            # OMS mencatat order yang disetujui sebagai in-flight sebelum intent berikutnya
            # dievaluasi (di bawah lock profil), jadi urutan paralel setara dengan berurutan.
            worst = _worst_notional(intent, snap)
            approved.append((intent.symbol, worst))
            order = ActiveOrder(intent.venue, intent.symbol, intent.side, intent.qty,
                                worst / intent.qty, False)  # fmt: skip
            snap = snap.with_order(order)
    asset_cap = snap.equity * LIMITS.max_asset_exposure_pct / 100
    gross_cap = snap.equity * LIMITS.max_gross_exposure_pct / 100
    for symbol in f.SYMBOLS:
        assert _exposure(snap, approved, symbol) <= asset_cap
    assert _exposure(snap, approved, None) <= gross_cap


# 2. Kill switch aktif: tidak ada intent penambah risiko yang disetujui ---------------------


@settings(max_examples=200, deadline=None)
@given(intents(reduce_only=False), st.sampled_from(["kill", "panic"]), st.booleans())
def test_invariant_2_no_risk_increasing_order_under_kill(
    intent: OrderIntent, mode: str, scope_global: bool
) -> None:
    kill = KillState(global_mode=mode) if scope_global else KillState(venues={"paper": mode})  # type: ignore[arg-type]

    assert not ENGINE.evaluate(intent, f.snapshot(kill=kill)).approved


# 3. Exception di pemeriksaan mana pun berarti REJECTED -------------------------------------


@pytest.mark.parametrize("index", range(len(checks_module.CHECKS)))
def test_invariant_3_exception_means_rejected(index: int, monkeypatch: pytest.MonkeyPatch) -> None:
    name, _check = checks_module.CHECKS[index]

    def explode(_ctx: object) -> object:
        raise RuntimeError("boom")

    patched = list(checks_module.CHECKS)
    patched[index] = (name, explode)  # type: ignore[assignment]
    monkeypatch.setattr("taos.risk.engine.CHECKS", tuple(patched))

    for intent, snap in (
        (f.intent(), f.snapshot()),
        (f.reduce("operator"), f.snapshot(positions=(f.long_position(),))),
    ):
        decision = ENGINE.evaluate(intent, snap)
        assert not decision.approved
        assert decision.failed_check == name


# 4. Harga basi berarti REJECTED untuk intent dari agent ------------------------------------


@settings(max_examples=200, deadline=None)
@given(intents(), st.floats(min_value=0.001, max_value=3600))
def test_invariant_4_stale_price_rejects_agent_intents(
    intent: OrderIntent, extra_age: float
) -> None:
    agent_intent = f.replace(intent, origin="agent")
    age = LIMITS.max_price_age_s + extra_age
    snap = f.snapshot(
        quotes={s: f.quote(s, age_s=age) for s in f.SYMBOLS}, positions=(f.long_position(),)
    )

    assert not ENGINE.evaluate(agent_intent, snap).approved


# 5. Deterministik ---------------------------------------------------------------------------


@settings(max_examples=200, deadline=None)
@given(intents(), snapshots())
def test_invariant_5_deterministic(intent: OrderIntent, snap: RiskSnapshot) -> None:
    assert ENGINE.evaluate(intent, snap) == ENGINE.evaluate(intent, snap)


# 6. Pembuka posisi tanpa stop valid atau dengan rugi-di-stop > R19 selalu REJECTED --------


@settings(max_examples=300, deadline=None)
@given(intents(reduce_only=False), snapshots())
def test_invariant_6_opening_needs_valid_bounded_stop(
    intent: OrderIntent, snap: RiskSnapshot
) -> None:
    decision = ENGINE.evaluate(intent, snap)
    if not decision.approved:
        return
    stop = intent.attached_stop_loss
    assert stop is not None
    low, high = _fill_bounds(intent, snap)
    quote = snap.quotes[intent.symbol]
    near, far = (low, high) if intent.side == "buy" else (high, low)
    if intent.side == "buy":
        assert stop < near
        assert stop < quote.bid
    else:
        assert stop > near
        assert stop > quote.ask
    assert abs(near - stop) >= snap.atr[intent.symbol] * LIMITS.min_stop_atr_mult
    loss = intent.qty * abs(far - stop) + intent.qty * high * snap.fee_rate * 2
    assert loss <= snap.equity * LIMITS.max_risk_per_trade_pct / 100


# 7. Pengurang risiko operator/guardian tidak pernah ditolak karena R4, R7, atau R13 --------


@settings(max_examples=300, deadline=None)
@given(
    st.sampled_from(["operator", "guardian"]),
    st.decimals(min_value=D("0.001"), max_value=D(2), places=3),
    st.floats(min_value=0, max_value=86_400),
    st.booleans(),
    st.booleans(),
)
def test_invariant_7_trusted_reducing_ignores_data_checks(
    origin: str, held: Decimal, age: float, has_book: bool, crossed_market: bool
) -> None:
    quotes = {
        s: f.quote(s, bid="50.00" if crossed_market else "99.99", age_s=age) for s in f.SYMBOLS
    }
    snap = f.snapshot(
        quotes=quotes,
        books={s: f.book(s, depth="0.00001") for s in f.SYMBOLS} if has_book else {},
        positions=(f.long_position(str(held)),),
        kill=KillState(global_mode="panic"),
        cooldown_until=f.NOW + timedelta(hours=1),
    )
    intent = f.reduce(origin, qty=str(held), type="market")

    decision = ENGINE.evaluate(intent, snap)

    assert decision.failed_check not in {"R4", "R7", "R13"}
    assert decision.approved, decision.reason


# Tambahan dari review silang: order pengurang tidak pernah melebihi posisi -----------------


@settings(max_examples=300, deadline=None)
@given(
    st.lists(
        st.tuples(origins, st.sampled_from(range(1, 80)).map(lambda n: D(n) / 100)),
        min_size=1,
        max_size=8,
    ),
    st.sampled_from(range(10, 200)).map(lambda n: D(n) / 100),
)
def test_approved_reduce_orders_never_exceed_position(
    requests: list[tuple[str, Decimal]], held: Decimal
) -> None:
    snap = f.snapshot(positions=(f.long_position(str(held)),))
    total = D(0)
    for origin, qty in requests:
        intent = f.reduce(origin, qty=str(qty))
        if ENGINE.evaluate(intent, snap).approved:
            total += qty
            snap = snap.with_order(ActiveOrder("paper", "BTC/USDT", "sell", qty, D(100), True))
    assert total <= held
