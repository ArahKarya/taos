"""Runtime live F3-2: shadow tidak pernah mengirim order, baseline saldo operator (B22), ekuitas
berbasis alokasi (B23), live_micro, dan penolakan start yang aman."""

import os
import threading
import time
from decimal import Decimal

import pytest

from taos.config.profile import init_profile
from taos.domain.types import OrderIntent
from taos.live_runtime import build_live_runtime
from taos.oms.reconcile import reconcile
from taos.run import RunOptions, run_profile
from taos.runtime import RuntimeConfigError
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
        assert runtime.oms.journal.external_balances("binance") == {"BTC": D(1), "USDT": D(10000)}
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
