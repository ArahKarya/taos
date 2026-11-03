"""Persist-before-execute (FR-CORE-02) dibuktikan dengan proses yang benar-benar mati."""

import subprocess
import sys
from pathlib import Path

from taos.core.loop import Agent
from taos.core.session_store import SessionStore
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, Usage
from taos.prompt.builder import SystemPrompt
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolEntry, ToolRegistry

SCRIPT = Path(__file__).with_name("crash_turn.py")


def test_crash_mid_tool_is_recoverable_and_never_reexecuted(tmp_path: Path) -> None:
    db_path, marker = tmp_path / "state.db", tmp_path / "ran.txt"

    completed = subprocess.run(  # noqa: S603 - argumen tetap dari test
        [sys.executable, str(SCRIPT), str(db_path), str(marker)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert completed.returncode == 1, completed.stderr
    assert marker.read_text().count("ran") == 1

    store = SessionStore.open(db_path)
    try:
        (session_id,) = [row[0] for row in store.connection.execute("SELECT id FROM sessions")]
        # Niat tool call sudah di DB sebelum proses mati.
        assert store.tool_call_status(session_id, "c1") == "running"

        loaded = store.resume_session(session_id)
        assert loaded.recovered_tool_calls == ("c1",)
        assert store.tool_call_status(session_id, "c1") == "interrupted"
        assert loaded.messages[-1].is_error

        # Lanjutkan sesi dengan prompt tersimpan; tool crash tetap terdaftar tapi tidak dipanggil.
        prompt = SystemPrompt.of(loaded.record.system_prompt)
        assert prompt.sha256 == loaded.record.system_prompt_sha256
        registry = ToolRegistry()
        registry.register(
            ToolEntry("crash", "debug", "crash", {"type": "object"}, lambda: marker.write_text("x"))
        )
        view = registry.view(["debug"])
        model = ScriptedModelClient(
            [NormalizedResponse("Tool tadi terputus; saya cek dulu.", (), "stop", Usage(1, 1), "m")]
        )
        agent = Agent(
            session=loaded.record,
            prompt=prompt,
            store=store,
            model=model,
            dispatcher=Dispatcher(view),
            tools=view.specs(),
        )

        result = agent.run_turn("lanjut")

        assert result.status == "completed"
        assert marker.read_text().count("ran") == 1  # tidak dijalankan ulang
        sent = model.calls[0]
        assert sent["system"] == loaded.record.system_prompt  # byte-identik setelah resume
        assert any(m.role == "tool" and m.is_error for m in sent["messages"])  # type: ignore[attr-defined]
    finally:
        store.close()
