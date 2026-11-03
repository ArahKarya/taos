import pytest

from taos.llm.retry import RetryPolicy, with_retry
from taos.llm.types import PermanentLlmError, TransientLlmError


class Recorder:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def __call__(self) -> str:
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return str(outcome)


def _run(outcomes: list[object], policy: RetryPolicy | None = None) -> tuple[str, list[float]]:
    sleeps: list[float] = []
    result = with_retry(
        Recorder(outcomes), policy or RetryPolicy(), sleep=sleeps.append, rng=lambda: 0.0
    )
    return result, sleeps


def test_success_without_retry() -> None:
    assert _run(["ok"]) == ("ok", [])


def test_transient_errors_are_retried_with_backoff() -> None:
    result, sleeps = _run([TransientLlmError("429"), TransientLlmError("503"), "ok"])

    assert result == "ok"
    assert sleeps == [1.0, 2.0]


def test_retry_after_is_honoured() -> None:
    _, sleeps = _run([TransientLlmError("429", retry_after=7.5), "ok"])

    assert sleeps == [7.5]


def test_retry_after_is_capped() -> None:
    _, sleeps = _run([TransientLlmError("429", retry_after=9999), "ok"])

    assert sleeps == [RetryPolicy().max_retry_after]


def test_jitter_increases_delay() -> None:
    sleeps: list[float] = []
    with_retry(
        Recorder([TransientLlmError("x"), "ok"]),
        RetryPolicy(),
        sleep=sleeps.append,
        rng=lambda: 1.0,
    )

    assert sleeps == [1.0 * (1 + RetryPolicy().jitter)]


def test_gives_up_after_max_attempts() -> None:
    recorder = Recorder([TransientLlmError(str(i)) for i in range(5)])

    with pytest.raises(TransientLlmError, match="2"):
        with_retry(recorder, RetryPolicy(max_attempts=3), sleep=lambda _s: None, rng=lambda: 0.0)
    assert recorder.calls == 3


def test_permanent_errors_are_not_retried() -> None:
    recorder = Recorder([PermanentLlmError("bad request", status=400), "ok"])

    with pytest.raises(PermanentLlmError):
        with_retry(recorder, RetryPolicy(), sleep=lambda _s: None, rng=lambda: 0.0)
    assert recorder.calls == 1


def test_delay_is_capped_at_max_delay() -> None:
    policy = RetryPolicy(max_attempts=6, base_delay=10, max_delay=25)

    outcomes: list[object] = [*[TransientLlmError("x")] * 5, "ok"]
    _, sleeps = _run(outcomes, policy)

    assert sleeps == [10, 20, 25, 25, 25]


@pytest.mark.parametrize("attempts", [0, -1])
def test_policy_requires_at_least_one_attempt(attempts: int) -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        RetryPolicy(max_attempts=attempts)
