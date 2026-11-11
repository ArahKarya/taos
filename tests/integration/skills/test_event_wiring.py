"""Perakitan sumber `event` untuk `taos run` (B52): tanpa kunci LLM = nonaktif, bukan crash."""

from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

from taos.config.profile import ProfilePaths, init_profile, profile_paths
from taos.config.schema import TaosConfig
from taos.event_wiring import build_event_source
from taos.skills.events import EventRequest
from taos.skills.schema import EmaCross, EventSignal
from tests.integration.oms.stack import SYMBOL, make_stack
from tests.integration.skills.test_runner import example

EVENT = EventSignal.model_validate(
    {"type": "event", "sources": [{"channel": "rss", "url": "https://feeds.example.org/x"}]}
)


def _paths() -> ProfilePaths:
    paths = profile_paths("demo")
    return paths if paths.config.exists() else init_profile("demo").paths


def test_no_event_strategy_builds_nothing(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    paths = _paths()
    out: list[str] = []
    with ExitStack() as es:
        built = build_event_source(
            paths, TaosConfig(), es, oms=stack.oms, strategies=(example(),), model=None,
            write=out.append,
        )  # fmt: skip
    stack.conn.close()
    assert built is None
    assert out == []


def test_missing_llm_key_makes_the_source_inactive(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    paths = _paths()
    strategy = example(signals=(EmaCross(type="ema_cross", fast=20, slow=50), EVENT))
    out: list[str] = []
    with ExitStack() as es:
        source = build_event_source(
            paths, TaosConfig(), es, oms=stack.oms, strategies=(strategy,), model=None,
            write=out.append,
        )  # fmt: skip
        assert source is not None
        answer = source.current(
            EventRequest("ema-trend-4h", "sid", SYMBOL, EVENT, datetime(2026, 11, 11, tzinfo=UTC))
        )
    stack.conn.close()
    assert isinstance(answer, str)
    assert "LLM" in answer
    assert any("inactive" in line for line in out)
