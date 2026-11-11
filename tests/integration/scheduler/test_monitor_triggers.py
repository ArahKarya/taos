"""Mode monitor di luar harga (FR-SCH-03): crossing, dedupe, cooldown, dan isi prompt."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.config.automation_schema import MonitorConfig
from taos.config.profile import init_profile
from taos.domain.types import OrderIntent, PriceQuote
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.scheduler.monitor import MonitorJob, MonitorSources
from tests.integration.test_operator import FakeSource

D = Decimal
SYMBOL = "BTC/USDT"


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


class Market:
    def __init__(self) -> None:
        self.mid, self.half_spread = D(100), D("0.01")
        self.funding = D("0.00001")  # pecahan per jam, seperti LiveMarket
        self.balance: Decimal | None = D(1000)

    def quote(self, symbol: str) -> PriceQuote | None:
        now = datetime.now(UTC)
        bid, ask = self.mid - self.half_spread, self.mid + self.half_spread
        return PriceQuote("binance", symbol, bid, ask, self.mid, now, now)

    def funding_rate(self, _symbol: str) -> Decimal:
        return self.funding

    def free_balance(self) -> Decimal | None:
        return self.balance


class Wakes:
    def __init__(self, *, consumed: bool = True) -> None:
        self.calls: list[tuple[str, str]] = []
        self.consumed = consumed

    def __call__(self, summary: str, prompt: str) -> tuple[bool, str]:
        self.calls.append((summary, prompt))
        return self.consumed, "agent woken" if self.consumed else "agent busy"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 11, 3, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _job(
    rt: TradingRuntime, market: Market, wakes: Wakes, clock: Clock | None = None, **kw: object
) -> MonitorJob:
    config = MonitorConfig.model_validate(
        {"name": "watch", "symbols": [SYMBOL], "move_pct": None, **kw}
    )
    sources = MonitorSources(
        funding=market.funding_rate, balance=market.free_balance, currency="USDT"
    )
    return MonitorJob(
        rt.paths, config, market.quote, wakes, sources=sources, clock=clock or Clock()
    )


def _run(job: MonitorJob) -> str:
    return job(datetime.now(UTC))


def test_funding_crossing_wakes_once_until_it_re_arms(runtime: TradingRuntime) -> None:
    market, wakes = Market(), Wakes()
    job = _job(runtime, market, wakes, funding_abs_gte="0.01")

    assert _run(job) == "baseline recorded"
    market.funding = D("0.0002")
    assert _run(job).startswith("threshold crossed")
    market.funding = D("0.00021")
    assert _run(job) == "changed below threshold"  # masih di atas ambang: tidak dibangunkan lagi
    market.funding = D("0.00005")
    _run(job)  # turun di bawah ambang: pemicu dipersenjatai lagi
    market.funding = D("-0.0003")
    assert _run(job).startswith("threshold crossed")

    assert len(wakes.calls) == 2
    summary, prompt = wakes.calls[0]
    assert "funding BTC/USDT 0.02%/h" in summary
    assert "funding BTC/USDT 0.02%/h (|rate| ≥ 0.01%/h)" in prompt
    assert "not typed by the operator" in prompt


def test_level_already_crossed_at_start_wakes_immediately(runtime: TradingRuntime) -> None:
    market, wakes = Market(), Wakes()
    market.funding = D("0.0005")

    assert _run(_job(runtime, market, wakes, funding_abs_gte="0.01")).startswith("threshold")
    assert len(wakes.calls) == 1


def test_spread_crossing(runtime: TradingRuntime) -> None:
    market, wakes = Market(), Wakes()
    job = _job(runtime, market, wakes, spread_pct_gte="0.5")
    _run(job)
    market.half_spread = D("0.3")  # spread 0.6 / mid 100 = 0.6%

    assert _run(job).startswith("threshold crossed")
    assert "spread BTC/USDT 0.6000% ≥ 0.5%" in wakes.calls[0][0]


def test_balance_drop_since_the_last_wake(runtime: TradingRuntime) -> None:
    market, wakes = Market(), Wakes()
    job = _job(runtime, market, wakes, balance_drop_pct="10")
    _run(job)
    market.balance = D(950)
    assert _run(job) == "changed below threshold"
    market.balance = D(890)
    assert _run(job).startswith("threshold crossed")
    market.balance = D(850)  # baseline baru 890: -4.5%
    assert _run(job) == "changed below threshold"

    assert len(wakes.calls) == 1
    assert "free USDT balance 1000 → 890 (-11.00%, threshold 10%)" in wakes.calls[0][1]


def test_balance_unavailable_does_not_wake(runtime: TradingRuntime) -> None:
    market, wakes = Market(), Wakes()
    market.balance = None
    job = _job(runtime, market, wakes, balance_drop_pct="10")
    _run(job)
    market.balance = D(1)

    _run(job)  # baseline saldo baru tercatat sekarang, bukan dianggap turun dari nol

    assert wakes.calls == []


def _open_position(rt: TradingRuntime) -> None:
    intent = OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="market", qty=D("0.1"),
        attached_stop_loss=D(90),
    )  # fmt: skip
    assert rt.oms.submit(intent).accepted
    rt.oms.sync()


def test_position_pnl_crossing(runtime: TradingRuntime) -> None:
    _open_position(runtime)
    market, wakes = Market(), Wakes()
    job = _job(runtime, market, wakes, position_pnl_pct_lte="-3", position_pnl_pct_gte="5")
    _run(job)
    market.mid = D(96)

    assert _run(job).startswith("threshold crossed")
    market.mid = D(106)
    assert _run(job).startswith("threshold crossed")

    assert "unrealized PnL BTC/USDT -" in wakes.calls[0][0]
    assert "≤ -3%" in wakes.calls[0][0]
    assert "≥ 5%" in wakes.calls[1][0]


def test_cooldown_defers_the_wake_without_losing_it(runtime: TradingRuntime) -> None:
    market, wakes, clock = Market(), Wakes(), Clock()
    job = _job(runtime, market, wakes, clock, spread_pct_gte="0.5", cooldown="30m")
    _run(job)
    market.half_spread = D("0.3")
    _run(job)
    market.half_spread = D("0.01")
    _run(job)  # re-arm
    market.half_spread = D("0.4")
    clock.now += timedelta(minutes=10)

    assert _run(job).startswith("cooldown")
    clock.now += timedelta(minutes=25)
    assert _run(job).startswith("threshold crossed")  # data sama, tetap dibangunkan

    assert len(wakes.calls) == 2


def test_busy_agent_retries_the_level_trigger(runtime: TradingRuntime) -> None:
    market, busy = Market(), Wakes(consumed=False)
    market.funding = D("0.0005")
    _run(_job(runtime, market, busy, funding_abs_gte="0.01"))
    free = Wakes()

    assert _run(_job(runtime, market, free, funding_abs_gte="0.01")).startswith("threshold")
    assert len(busy.calls) == len(free.calls) == 1


def test_funding_failure_is_quiet(runtime: TradingRuntime) -> None:
    def broken(_symbol: str) -> Decimal:
        raise ValueError("feed down")

    market, wakes = Market(), Wakes()
    config = MonitorConfig.model_validate(
        {"name": "w", "symbols": [SYMBOL], "move_pct": None, "funding_abs_gte": "0.01"}
    )
    job = MonitorJob(runtime.paths, config, market.quote, wakes,
                     sources=MonitorSources(funding=broken))  # fmt: skip

    assert _run(job) == "baseline recorded"
    assert wakes.calls == []


def test_prompt_never_contains_secrets(runtime: TradingRuntime) -> None:
    runtime.paths.env.write_text("WEBHOOK_SECRET=" + "s" * 40 + "\n", encoding="utf-8")
    market, wakes = Market(), Wakes()
    market.funding = D("0.0005")
    _run(_job(runtime, market, wakes, funding_abs_gte="0.01"))

    assert "s" * 40 not in wakes.calls[0][1]


def test_webhook_origin_is_stated_in_the_prompt(runtime: TradingRuntime) -> None:
    market, wakes = Market(), Wakes()
    market.funding = D("0.0005")
    job = _job(runtime, market, wakes, funding_abs_gte="0.01")

    assert job.evaluate(wakes, origin="webhook").startswith("threshold crossed")
    assert "evaluated early on an authenticated webhook request" in wakes.calls[0][1]


def test_webhook_evaluation_never_consumes_the_scheduled_trigger(
    runtime: TradingRuntime,
) -> None:
    """Review M3: pemegang rahasia webhook tidak boleh mendahului run terjadwal (agent penuh)."""
    market, scheduled, hooked, clock = Market(), Wakes(), Wakes(), Clock()
    job = _job(runtime, market, scheduled, clock, funding_abs_gte="0.01", cooldown="1h")
    _run(job)
    market.funding = D("0.0005")

    assert job.evaluate(hooked, origin="webhook").startswith("threshold crossed")
    assert job.evaluate(hooked, origin="webhook").startswith("threshold crossed")  # tanpa cooldown
    assert _run(job).startswith("threshold crossed")

    assert len(hooked.calls) == 2
    assert len(scheduled.calls) == 1


def test_webhook_evaluation_respects_the_scheduled_cooldown(runtime: TradingRuntime) -> None:
    market, scheduled, hooked, clock = Market(), Wakes(), Wakes(), Clock()
    job = _job(runtime, market, scheduled, clock, spread_pct_gte="0.5", cooldown="1h")
    _run(job)
    market.half_spread = D("0.3")
    _run(job)  # bangun terjadwal: cooldown 1 jam mulai
    market.half_spread = D("0.01")
    _run(job)
    market.half_spread = D("0.4")

    assert job.evaluate(hooked, origin="webhook").startswith("cooldown")
    assert hooked.calls == []
