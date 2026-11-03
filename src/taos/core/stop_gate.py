"""Gerbang berhenti (FR-CORE-05): pemeriksa bisa menolak jawaban final dan memberi dorongan."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from taos.llm.types import Message
from taos.tools.dispatch import ToolResult

_log = logging.getLogger("taos.core")
MAX_NUDGES = 3  # batas agar pemeriksa yang keliru tidak membuat loop berputar tanpa akhir
NUDGE_PREFIX = "[TAOS] "


@dataclass(frozen=True)
class Nudge:
    message: str


@dataclass(frozen=True)
class TurnView:
    """Yang dilihat pemeriksa: jawaban final kandidat dan isi giliran ini."""

    final_text: str
    turn_messages: tuple[Message, ...]
    tool_results: tuple[ToolResult, ...]


StopChecker = Callable[[TurnView], Nudge | None]


def evaluate(checkers: Sequence[StopChecker], view: TurnView) -> Nudge | None:
    for checker in checkers:
        try:
            nudge = checker(view)
        except Exception:
            # Pemeriksa yang rusak tidak boleh diam-diam meloloskan jawaban (fail-closed);
            # MAX_NUDGES menjamin loop tetap berhenti.
            _log.exception("stop-gate checker failed")
            return Nudge("Re-check the results of this turn before giving a final answer.")
        if nudge is not None:
            return nudge
    return None
