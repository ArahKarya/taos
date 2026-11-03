"""Subprocess untuk test crash-injection: satu giliran yang mati di tengah tool."""

import os
import sys
from pathlib import Path

from taos.core.loop import Agent
from taos.core.session_store import SessionStore
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, ToolCall, Usage
from taos.prompt.builder import SystemPrompt
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolEntry, ToolRegistry

PROMPT = SystemPrompt.of("You are TAOS (crash test).\n")


def main(db_path: Path, marker: Path) -> None:
    def crash() -> None:
        with marker.open("a", encoding="utf-8") as handle:
            handle.write("ran\n")
        os._exit(1)  # mati tanpa cleanup, seperti listrik padam

    registry = ToolRegistry()
    registry.register(ToolEntry("crash", "debug", "crash", {"type": "object"}, crash))
    view = registry.view(["debug"])
    store = SessionStore.open(db_path)
    session = store.create_session(
        profile="demo", model="m", system_prompt=PROMPT.text, toolsets=("debug",)
    )
    response = NormalizedResponse("", (ToolCall("c1", "crash"),), "tool_calls", Usage(1, 1), "m")
    agent = Agent(
        session=session,
        prompt=PROMPT,
        store=store,
        model=ScriptedModelClient([response]),
        dispatcher=Dispatcher(view),
        tools=view.specs(),
    )
    agent.run_turn("jalankan crash")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
