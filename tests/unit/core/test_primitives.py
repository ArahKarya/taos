import pytest

from taos.core.budget import IterationBudget
from taos.core.interrupt import InterruptFlag


def test_budget_counts_and_stops() -> None:
    budget = IterationBudget(2)

    assert budget.try_consume()
    assert budget.try_consume()
    assert not budget.try_consume()
    assert (budget.used, budget.remaining) == (2, 0)


@pytest.mark.parametrize("limit", [0, -3])
def test_budget_needs_positive_limit(limit: int) -> None:
    with pytest.raises(ValueError, match=">= 1"):
        IterationBudget(limit)


def test_interrupt_flag_lifecycle() -> None:
    flag = InterruptFlag()
    assert not flag.is_set()
    assert not flag.wait(0.01)

    flag.set("kill")
    assert flag.is_set()
    assert flag.wait(0)
    assert flag.reason == "kill"

    flag.clear()
    assert not flag.is_set()
    assert flag.reason == ""
