"""Runtime live F3-2: shadow tidak pernah mengirim order, baseline saldo operator (B22), ekuitas
berbasis alokasi (B23), live_micro, dan penolakan start yang aman."""

import logging
import os
import threading
import time
from datetime import timedelta
from decimal import Decimal

import pytest

from taos.config.profile import init_profile, profile_paths
from taos.domain.types import OrderIntent
from taos.live_runtime import build_live_runtime
from taos.oms.clock_drift import ClockDriftMonitor
from taos.oms.reconcile import reconcile
from taos.run import RunOptions, run_profile
from taos.runtime import RuntimeConfigError, build_paper_runtime
from tests.integration.test_operator import FakeSource
from tests.integration.venues.fake_binance import FakeBinance

D = Decimal
SYMBOL = "BTC/USDT"
CONFIG = """mode: {mode}
equity_allocation: 300
venues:
  binance:
    type: ccxt
    exchange: binance
    testnet: true
risk:
  allowlist:
    binance: [BTC/USDT]
"""


class Source(FakeSource):
    """Harga yang sama dengan FakeBinance (100.00)."""

    def __init__(self) -> None:
        super().__init__()
        self.bid, self.ask = D("99.99"), D("100.01")


def _profile(mode: str, *, name: str = "live") -> None:
    paths = init_profile(name).paths
    paths.config.write_text(CONFIG.format(mode=mode), encoding="utf-8")
    paths.env.write_text("BINANCE_API_KEY=k\nBINANCE_API_SECRET=s\n", encoding="utf-8")
    os.chmod(paths.env, 0o600)


def _fake() -> FakeBinance:
    fake = FakeBinance(usdt="10000")
    fake.balances["BTC"] = D(1)  # koin milik operator sebelum TAOS
    return fake


def _runtime(fake: FakeBinance):  # type: ignore[no-untyped-def]
    runtime, note = build_live_runtime(
        "live", client_factory=lambda _c, _s: fake, source=Source(), with_cache=False
    )
    return runtime, note


def _buy(qty: str = "0.05") -> OrderIntent:
    return OrderIntent(venue="binance", symbol=SYMBOL, side="buy", type="market", qty=D(qty),
                       attached_stop_loss=D(97))  # fmt: skip


def test_shadow_runs_intents_through_risk_but_never_sends_orders() -> None:
    _profile("shadow")
    fake = _fake()
    runtime, note = _runtime(fake)
    try:
        assert note == "API key has no withdrawal permission"
        result = runtime.oms.submit(_buy())

        assert result.decision.approved, result.reason
        assert fake.posted == []  # tidak ada POST /order sama sekali
        record = runtime.oms.journal.order(result.order_id)  # type: ignore[arg-type]
        assert record is not None
        assert record.status == "EXPIRED"
        assert runtime.oms.journal.position("binance", SYMBOL) is None
    finally:
        runtime.close()


def test_existing_coins_become_an_operator_baseline_and_reconcile_is_clean() -> None:
    _profile("shadow")
    fake = _fake()
    runtime, _note = _runtime(fake)
    try:
        # Modal TAOS (equity_allocation 300 USDT) bukan milik operator.
        assert runtime.oms.journal.external_balances("binance") == {"BTC": D(1), "USDT": D(9700)}
        assert runtime.oms.journal.reconciliation_ok("binance")
        fake.balances["BTC"] += D("0.5")  # deposit operator setelah start
        assert reconcile(runtime.oms) == "mismatch"  # tidak diadopsi diam-diam (R5 memblokir)
    finally:
        runtime.close()


def test_equity_is_the_allocation_not_the_whole_account() -> None:
    _profile("live_micro")
    runtime, _note = _runtime(_fake())
    try:
        snapshot = runtime.oms.snapshot()
        assert snapshot.equity == D(300)  # akun bernilai ~10.100, alokasi 300 (B23)
        too_big = runtime.oms.submit(_buy("0.2"))  # 20 USD > 2% x 300 dan > plafon micro 15
        assert not too_big.accepted
    finally:
        runtime.close()


def test_live_micro_sends_real_orders_with_native_stops() -> None:
    _profile("live_micro")
    fake = _fake()
    runtime, _note = _runtime(fake)
    try:
        result = runtime.oms.submit(_buy("0.05"))
        assert result.accepted, result.reason
        assert [p["type"] for p in fake.posted] == ["MARKET", "STOP_LOSS_LIMIT"]
        position = runtime.oms.journal.position("binance", SYMBOL)
        assert position is not None
        assert position.qty == D("0.04995")
        assert reconcile(runtime.oms) in {"ok", "dust_only"}  # baseline 1 BTC tidak dihitung
    finally:
        runtime.close()


def test_key_with_withdrawals_refuses_to_start() -> None:
    _profile("live_micro")
    fake = _fake()
    fake.withdrawals = True
    _profile_mainnet()
    with pytest.raises(RuntimeConfigError, match="withdraw"):
        build_live_runtime("main", client_factory=lambda _c, _s: fake, source=Source(),
                           with_cache=False)  # fmt: skip


def _profile_mainnet() -> None:
    paths = init_profile("main").paths
    mainnet = CONFIG.format(mode="live_micro").replace("testnet: true", "testnet: false")
    paths.config.write_text(mainnet, encoding="utf-8")
    paths.env.write_text("BINANCE_API_KEY=k\nBINANCE_API_SECRET=s\n", encoding="utf-8")
    os.chmod(paths.env, 0o600)


@pytest.mark.parametrize("mode", ["paper", "live"])
def test_non_live_modes_are_refused(mode: str) -> None:
    _profile(mode)
    with pytest.raises(RuntimeConfigError):
        build_live_runtime("live", client_factory=lambda _c, _s: _fake(), source=Source(),
                           with_cache=False)  # fmt: skip


def test_missing_keys_refuse_to_start() -> None:
    paths = init_profile("nokeys").paths
    paths.config.write_text(CONFIG.format(mode="shadow"), encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="BINANCE_API_KEY"):
        build_live_runtime("nokeys", client_factory=lambda _c, _s: _fake(), source=Source(),
                           with_cache=False)  # fmt: skip


def test_taos_run_starts_in_shadow_and_reports_the_mode() -> None:
    _profile("shadow")
    output: list[str] = []
    stop = threading.Event()
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(run_profile(
        RunOptions("live", tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=Source(), client_factory=lambda _c, _s: _fake(),
    )))  # fmt: skip
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not any("Ctrl-C" in line for line in output):
        time.sleep(0.05)
    stop.set()
    thread.join(10)

    assert codes == [0], output
    assert any("SHADOW (orders are never sent)" in line for line in output)


def test_taos_run_refuses_full_live() -> None:
    _profile("live")
    lines: list[str] = []
    assert run_profile(RunOptions("live"), write=lines.append) == 1
    assert "T3" in lines[0]


def test_close_never_sells_the_operators_coins() -> None:
    # Journal mengira TAOS memegang 0.04995 BTC, tetapi koin itu sudah dijual operator manual:
    # saldo tinggal baseline 1 BTC. Penutupan tidak boleh menjual koin operator (review #62).
    _profile("live_micro")
    fake = _fake()
    runtime, _note = _runtime(fake)
    try:
        assert runtime.oms.submit(_buy("0.05")).accepted
        fake.balances["BTC"] = D(1)  # bagian TAOS lenyap di luar TAOS
        sells_before = sum(1 for p in fake.posted if p["side"] == "SELL" and p["type"] == "MARKET")

        runtime.oms.close_position("binance", SYMBOL, origin="operator", reason="exit")

        sells = [p for p in fake.posted if p["side"] == "SELL" and p["type"] == "MARKET"]
        assert len(sells) == sells_before  # tidak ada jual: porsi TAOS = 0
        assert fake.balances["BTC"] == D(1)
    finally:
        runtime.close()


def test_direct_panic_closes_live_positions_on_the_live_venue() -> None:
    from taos import operator  # noqa: PLC0415

    _profile("live_micro")
    fake = _fake()
    runtime, _note = _runtime(fake)
    try:
        assert runtime.oms.submit(_buy("0.05")).accepted
    finally:
        runtime.close()

    outcome = operator.panic("live", source=Source(), client_factory=lambda _c, _s: fake)

    assert outcome.delegated_to_pid is None
    assert outcome.closed == 1
    assert fake.balances["BTC"] >= D(1)  # koin operator utuh


def test_panic_that_cannot_run_says_so_clearly() -> None:
    import ccxt  # noqa: PLC0415

    from taos import operator  # noqa: PLC0415

    _profile("live_micro")
    fake = _fake()
    fake.fail_next = ccxt.NetworkError("dns failure")

    with pytest.raises(operator.PanicNotExecutedError, match="NOT executed"):
        operator.panic("live", source=Source(), client_factory=lambda _c, _s: fake)
    assert operator.status("live").global_mode == "panic"  # tetap aktif untuk taos run


def test_operator_accepts_a_new_baseline_after_a_deposit() -> None:
    from taos import operator  # noqa: PLC0415

    _profile("live_micro")
    fake = _fake()
    runtime, _note = _runtime(fake)
    runtime.close()
    fake.balances["BTC"] += D("0.5")  # deposit operator

    preview = operator.baseline("live", client_factory=lambda _c, _s: fake)
    assert not preview.applied
    assert preview.proposed["BTC"] == D("1.5")

    accepted = operator.baseline("live", accept=True, client_factory=lambda _c, _s: fake)
    assert accepted.applied
    runtime, _note = _runtime(fake)
    try:
        assert runtime.oms.journal.reconciliation_ok("binance")
    finally:
        runtime.close()


def test_live_start_on_a_used_paper_journal_is_refused() -> None:
    _profile("shadow")
    paths = __import__("taos.config.profile", fromlist=["profile_paths"]).profile_paths("live")
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    paper = build_paper_runtime("live", source=Source(), with_cache=False)
    try:
        intent = OrderIntent(venue="paper", symbol=SYMBOL, side="buy", type="market",
                             qty=D("0.05"), attached_stop_loss=D(97))  # fmt: skip
        assert paper.oms.submit(intent).accepted
    finally:
        paper.close()
    paths.config.write_text(CONFIG.format(mode="shadow"), encoding="utf-8")  # jadi profil live

    with pytest.raises(RuntimeConfigError, match="trading history"):
        _runtime(_fake())


def test_equity_is_capped_by_coins_taos_actually_owns() -> None:
    _profile("live_micro")
    fake = _fake()
    runtime, _note = _runtime(fake)
    try:
        fake.balances["USDT"] = D(9800)  # operator menarik 200 dari porsi TAOS
        assert runtime.oms.snapshot().equity == D(100)  # 9800 - baseline 9700
    finally:
        runtime.close()


def test_baseline_accept_refuses_when_taos_coins_went_missing() -> None:
    from taos import operator  # noqa: PLC0415

    _profile("live_micro")
    fake = _fake()
    runtime, _note = _runtime(fake)
    try:
        assert runtime.oms.submit(_buy("0.05")).accepted
    finally:
        runtime.close()
    fake.balances["BTC"] = D(1)  # operator menjual koin TAOS secara manual

    with pytest.raises(ValueError, match="holds less than TAOS"):
        operator.baseline("live", accept=True, client_factory=lambda _c, _s: fake)


def test_failed_first_start_does_not_block_the_next_start() -> None:
    import ccxt  # noqa: PLC0415

    from taos.journal import db  # noqa: PLC0415

    _profile("shadow")
    fake = _fake()
    paths = __import__("taos.config.profile", fromlist=["profile_paths"]).profile_paths("live")
    conn = db.open_database(paths.trades_db, "trades")  # start pertama sempat mencatat snapshot
    conn.execute(
        "INSERT INTO pnl_snapshots (id, profile, equity, realized, unrealized, llm_cost, at)"
        " VALUES ('x', 'live', '300', '0', '0', '0', '2026-01-01T00:00:00+00:00')"
    )
    conn.close()
    del ccxt

    runtime, _note = _runtime(fake)
    try:
        assert runtime.oms.journal.external_balances("binance") is not None
        assert runtime.oms.journal.reconciliation_ok("binance")
    finally:
        runtime.close()


# --- PRD 8.3 butir 4 dan 5: pemicu kill switch dirakit dari config -------------------------


def test_binance_runtime_checks_clock_drift_with_the_configured_limits() -> None:
    _profile("shadow")
    paths = profile_paths("live")
    text = paths.config.read_text(encoding="utf-8")
    paths.config.write_text(
        text + "  max_clock_drift_s: 3\n  reconcile_kill_after_s: 120\n", encoding="utf-8"
    )
    fake = _fake()
    fake.skew_ms = 9000
    runtime, _note = _runtime(fake)
    try:
        check = runtime.clock_check
        assert isinstance(check, ClockDriftMonitor)
        assert check.max_drift == timedelta(seconds=3)
        assert runtime.reconciler.kill_after == timedelta(seconds=120)
        first = check.tick()
        check._last = None  # pyright: ignore[reportPrivateUsage] - putaran berikutnya
        second = check.tick()
        state = runtime.oms.killswitch.state()
    finally:
        runtime.close()

    assert first is not None
    assert second is not None
    assert first > timedelta(seconds=8)
    assert state.global_mode == "kill"


def test_paper_runtime_reports_clock_drift_as_not_checked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    init_profile("paper")
    with caplog.at_level(logging.INFO, logger="taos.runtime"):
        runtime = build_paper_runtime("paper", source=Source(), with_cache=False)
    try:
        assert runtime.clock_check is None
        assert runtime.reconciler.kill_after == timedelta(seconds=300)
    finally:
        runtime.close()
    assert "not checked" in caplog.text


def test_taos_run_reports_the_clock_check() -> None:
    _profile("shadow")
    output: list[str] = []
    stop = threading.Event()
    thread = threading.Thread(target=lambda: run_profile(
        RunOptions("live", tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=Source(), client_factory=lambda _c, _s: _fake(),
    ))  # fmt: skip
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not any("Ctrl-C" in line for line in output):
        time.sleep(0.05)
    stop.set()
    thread.join(10)

    assert "Clock drift vs binance: checked every 60s, kill switch above 5s" in output
