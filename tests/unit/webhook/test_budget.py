"""Sub-budget harian webhook (review M2): terpisah dari budget LLM, bertahan saat restart."""

from datetime import UTC, datetime, timedelta

from taos.webhook.budget import WebhookBudget

from taos.config.profile import init_profile


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 11, 23, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_reserve_until_the_daily_cap_then_refuse() -> None:
    paths = init_profile("b").paths
    budget = WebhookBudget(paths.state_db, wakes_per_day=2, pipelines_per_day=1, clock=Clock())

    assert budget.reserve("wake")
    assert budget.reserve("wake")
    assert not budget.reserve("wake")
    assert budget.reserve("pipeline")
    assert not budget.reserve("pipeline")


def test_refund_returns_an_unused_reservation() -> None:
    paths = init_profile("b").paths
    budget = WebhookBudget(paths.state_db, wakes_per_day=1, pipelines_per_day=1, clock=Clock())
    budget.reserve("wake")
    budget.refund("wake")

    assert budget.reserve("wake")
    budget.refund("pipeline")  # tanpa pemakaian: tidak pernah negatif
    assert budget.used("pipeline") == 0


def test_usage_survives_restart_and_resets_next_utc_day() -> None:
    paths = init_profile("b").paths
    clock = Clock()
    WebhookBudget(paths.state_db, wakes_per_day=1, pipelines_per_day=1, clock=clock).reserve("wake")
    again = WebhookBudget(paths.state_db, wakes_per_day=1, pipelines_per_day=1, clock=clock)

    assert not again.reserve("wake")
    clock.now += timedelta(hours=2)
    assert again.reserve("wake")
