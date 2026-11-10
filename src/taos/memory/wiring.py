"""Satu titik perakitan memori untuk sesi agent (chat, Telegram, strategi)."""

from collections.abc import Sequence
from dataclasses import dataclass

from taos.config.profile import ProfilePaths
from taos.memory.provider import MemoryManager, NotesProvider, TradeMemoryProvider


@dataclass(frozen=True)
class SessionMemory:
    snapshot: str  # beku di prompt sistem (FR-MEM-01)
    manager: MemoryManager  # prefetch berpagar per pesan user (FR-MEM-03)

    def context(self, user_text: str) -> str:
        return self.manager.with_context(user_text)


PRIVATE_FROM_RESEARCH = "research"


def session_memory(
    paths: ProfilePaths, symbols: Sequence[str], toolsets: Sequence[str]
) -> SessionMemory:
    """Memori dan riwayat trade adalah data privat: sesi `research` (yang bisa mengirim URL ke
    luar) tidak mendapat snapshot maupun prefetch (review #96, H1/M1; sama dengan #52)."""
    if PRIVATE_FROM_RESEARCH in toolsets:
        return SessionMemory(snapshot="", manager=MemoryManager([]))
    notes = NotesProvider(paths.state_db)
    trades = TradeMemoryProvider(paths.trades_db, symbols=symbols)
    return SessionMemory(snapshot=notes.system_prompt_block(), manager=MemoryManager([trades]))
