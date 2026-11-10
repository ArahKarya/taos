"""Toolset `memory` (F5-1, B29): agent mengelola catatan agent dan mengusulkan profil operator.

Tidak ada tool yang menulis profil operator langsung; usulan menunggu `/memory accept <id>`.
Di sesi yang juga memegang toolset `research`, setiap tulisan ditandai eksternal karena teks dari
sumber luar bisa ikut tersalin (NFR-10).
"""

from collections.abc import Callable
from pathlib import Path

from taos.memory.store import AGENT_NOTES, OPERATOR_PROFILE, MemoryStore
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "memory"
# Ruang untuk tanda "[external, unverified] " di dalam batas entri 300 karakter (review #96, L4).
_TEXT = {"type": "string", "minLength": 1, "maxLength": 270}


def register_memory_tools(
    registry: ToolRegistry, state_db: Path, *, force_external: bool = False
) -> None:
    def with_store[T](action: Callable[[MemoryStore], T]) -> T:
        store = MemoryStore.open(state_db)  # koneksi per panggilan: tool berjalan di thread lain
        try:
            return action(store)
        finally:
            store.close()

    def view() -> dict[str, object]:
        return with_store(lambda s: {
            "agent_notes": s.entries(AGENT_NOTES),
            "operator_profile": s.entries(OPERATOR_PROFILE),
            "pending_profile_proposals": [{"id": p.id, "entry": p.entry} for p in s.pending()],
        })  # fmt: skip

    def add(text: str, external: bool = False) -> dict[str, object]:
        mark = external or force_external
        return {"saved": with_store(lambda s: s.add(AGENT_NOTES, text, external=mark))}

    def replace(old: str, new: str, external: bool = False) -> dict[str, object]:
        mark = external or force_external
        return {"saved": with_store(lambda s: s.replace(AGENT_NOTES, old, new, external=mark))}

    def remove(old: str) -> dict[str, object]:
        return {"removed": with_store(lambda s: s.remove(AGENT_NOTES, old))}

    def propose(text: str) -> dict[str, object]:
        proposal = with_store(lambda s: s.propose_profile(text))
        return {
            "proposal": proposal,
            "status": "pending",
            "next": "Tell the operator to review it with /memory; it is not saved until approved",
        }

    external = {"type": "boolean", "description": "true if the text comes from outside sources"}
    for name, description, properties, required, handler, untrusted in (
        ("memory_view", "Show agent notes, operator profile, and pending profile proposals.",
         {}, [], view, True),
        ("memory_add", "Add one short lesson to the agent notes (persists across sessions).",
         {"text": _TEXT, "external": external}, ["text"], add, False),
        ("memory_replace", "Replace the agent-notes entry that contains `old` with `new`.",
         {"old": _TEXT, "new": _TEXT, "external": external}, ["old", "new"], replace, False),
        ("memory_remove", "Remove the agent-notes entry that contains `old`.",
         {"old": _TEXT}, ["old"], remove, False),
        ("memory_propose_profile",
         "Propose a fact about the operator's preferences; the operator must approve it.",
         {"text": _TEXT}, ["text"], propose, False),
    ):  # fmt: skip
        registry.register(
            ToolEntry(
                name=name,
                toolset=TOOLSET,
                description=description,
                schema={
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                handler=handler,
                untrusted_output=untrusted,
            )
        )
