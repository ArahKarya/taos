"""Runtime paper: R17 membaca biaya LLM hari ini dari llm_costs; snapshot PnL berkala aktif."""

from decimal import Decimal

from taos.domain.types import OrderIntent
from taos.oms.costs import LlmCostLedger
from taos.runtime import build_paper_runtime
from tests.integration.test_operator import SYMBOL, FakeSource, _profile

D = Decimal


def _intent() -> OrderIntent:
    return OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="market", qty=D("0.1"),
        attached_stop_loss=D(97),
    )  # fmt: skip


def test_llm_cost_over_daily_budget_blocks_new_entries() -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        ledger = LlmCostLedger.for_oms(runtime.oms)
        ledger.record(session_id="s1", model="m", task="agent", input_tokens=1,
                      output_tokens=1, cost_usd=D(25), priced=True)  # fmt: skip

        assert runtime.oms.snapshot().llm_cost_today == D(25)
        result = runtime.oms.submit(_intent())
        assert not result.accepted
        assert result.reason.startswith("R17")
    finally:
        runtime.close()


def test_unpriced_usage_is_visible_to_the_risk_snapshot() -> None:
    _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        LlmCostLedger.for_oms(runtime.oms).record(
            session_id="s1", model="m", task="agent", input_tokens=1, output_tokens=1,
            cost_usd=D(0), priced=False,
        )  # fmt: skip
        snapshot = runtime.oms.snapshot()
        assert snapshot.llm_unpriced_today
        assert runtime.oms.submit(_intent()).accepted  # paper: tanpa harga tidak memblokir
    finally:
        runtime.close()


def test_runtime_records_pnl_snapshots() -> None:
    paths = _profile()
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        runtime.pnl.tick()
        count = runtime.connection.execute("SELECT COUNT(*) FROM pnl_snapshots").fetchone()[0]
        assert count == 1
    finally:
        runtime.close()
    del paths
