import json
from datetime import UTC, datetime

from taos.llm.types import ToolCall
from taos.tools.builtin.debug import register_debug_tools
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry


def test_debug_tools() -> None:
    registry = ToolRegistry()
    register_debug_tools(registry, clock=lambda: datetime(2026, 11, 3, 12, 0, tzinfo=UTC))
    dispatcher = Dispatcher(registry.view(["debug"]))

    echo = json.loads(dispatcher.dispatch(ToolCall("c1", "echo", {"text": "halo"})).content)
    now = json.loads(dispatcher.dispatch(ToolCall("c2", "utc_now")).content)

    assert echo["data"] == {"text": "halo"}
    assert now["data"] == {"utc": "2026-11-03T12:00:00+00:00"}
    assert {s.name for s in registry.view(["debug"]).specs()} == {"echo", "utc_now"}
