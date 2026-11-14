"""Monitor Live: setiap evaluasi strategi per simbol = span `strategy` dengan kode hasilnya."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.obs import activity
from tests.integration.oms.stack import SYMBOL, Stack, make_stack
from tests.integration.skills.test_runner import ScriptedMarket, _run, _runner, example


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


def _ends(rec: activity.Recorder) -> list[tuple[object, object, object]]:
    events = rec.snapshot(after=None, limit=200)["events"]
    return [(e["name"], e["status"], e["attrs"]) for e in events  # type: ignore[index, union-attr]
            if e["kind"] == "strategy" and e["phase"] == "end"]  # type: ignore[index]  # fmt: skip


def test_strategy_evaluation_records_the_step_status(
    stack: Stack, activity_ring: activity.Recorder
) -> None:
    strategy = example()
    runner = _runner(stack, strategy, ScriptedMarket(stack))
    _run(runner, strategy)
    stack.set_price("90", "90.02")
    stack.tick()
    _run(runner, strategy)

    ends = _ends(activity_ring)
    assert [status for _n, status, _a in ends] == ["submitted", "duplicate"]
    assert {name for name, _s, _a in ends} == {strategy.spec.name}
    start = next(e for e in activity_ring.snapshot(after=None, limit=200)["events"]  # type: ignore[union-attr]
                 if e["kind"] == "strategy")  # type: ignore[index]  # fmt: skip
    assert start["attrs"] == {"symbol": SYMBOL, "timeframe": "4h"}  # type: ignore[index]
