"""NFR-04: risk check <= 50 ms per intent (tanpa I/O; data dari snapshot yang sudah di-cache).

Snapshot representatif: 8 simbol dengan book 20 level, 5 posisi, 12 order aktif, dan semua
pemeriksaan R1-R19 berjalan (engine tidak berhenti di kegagalan pertama).

Kenapa batasnya p95 < 25 ms, bukan 50 ms: setengah anggaran menyisakan ruang untuk OMS yang
membangun snapshot, tetapi ratusan kali di atas waktu nyata (~0,05 ms di laptop M-series; mesin
20x lebih lambat seperti Raspberry Pi pun masih ~1 ms), jadi CI yang lambat/sibuk tidak flaky.
p95, bukan maksimum, agar satu jeda GC atau penjadwalan OS tidak menggagalkan test; regresi
algoritmik (mis. O(n^2) per order) tetap tertangkap karena menggeser seluruh distribusi.
"""

import time
from decimal import Decimal

from taos.domain.types import Balance, OrderBook, Position
from taos.risk.checks import CHECKS
from taos.risk.snapshot import ActiveOrder, RiskSnapshot
from tests.unit.risk.factory import NOW, engine, intent, quote, rules, snapshot

D = Decimal
SYMBOLS = tuple(f"{base}/USDT" for base in ("BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOT", "LTC"))
WARMUP = 50
RUNS = 400
REQUIREMENT_MS = 50
P95_BOUND_MS = REQUIREMENT_MS / 2


def _book(symbol: str) -> OrderBook:
    bids = tuple((D("99.99") - D("0.01") * i, D(5)) for i in range(20))
    asks = tuple((D("100.01") + D("0.01") * i, D(5)) for i in range(20))
    return OrderBook("paper", symbol, bids, asks, NOW, NOW)


def representative_snapshot() -> RiskSnapshot:
    positions = tuple(
        Position("paper", s, D("0.05"), D(100), stop_price=D(97), stop_mode="native")
        for s in SYMBOLS[1:6]
    )
    orders = tuple(
        ActiveOrder("paper", s, "sell", D("0.05"), D(97), reduce_only=True) for s in SYMBOLS[1:6]
    ) + tuple(
        ActiveOrder("paper", s, "buy", D("0.01"), D(95), reduce_only=False) for s in SYMBOLS[1:8]
    )
    return snapshot(
        market_rules={s: rules(s) for s in SYMBOLS},
        quotes={s: quote(s) for s in SYMBOLS},
        books={s: _book(s) for s in SYMBOLS},
        atr={s: D(2) for s in SYMBOLS},
        balances={"USDT": Balance("USDT", D(1000)), "ETH": Balance("ETH", D("0.05"))},
        positions=positions,
        active_orders=orders,
        orders_last_minute=2,
        orders_today=20,
    )


def _percentile(samples: list[int], fraction: float) -> int:
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def test_evaluate_p95_is_well_under_the_50ms_budget() -> None:
    risk = engine(allowlist={"paper": list(SYMBOLS)})
    snap = representative_snapshot()
    order = intent()
    decision = risk.evaluate(order, snap)
    # Jalur terpanjang: intent pembuka yang disetujui, semua pemeriksaan ikut diukur.
    assert decision.approved, decision.reason
    assert len(decision.checks) == len(CHECKS)

    for _ in range(WARMUP):
        risk.evaluate(order, snap)
    samples: list[int] = []
    for _ in range(RUNS):
        start = time.perf_counter_ns()
        risk.evaluate(order, snap)
        samples.append(time.perf_counter_ns() - start)

    p50_ms = _percentile(samples, 0.50) / 1_000_000
    p95_ms = _percentile(samples, 0.95) / 1_000_000
    assert p95_ms < P95_BOUND_MS, f"risk evaluate p50={p50_ms:.3f} ms p95={p95_ms:.3f} ms"
