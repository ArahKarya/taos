"""Toolset `review`: tool `review_candidate` untuk mode strategi `llm_filter` (FR-SKL-05).

LLM hanya bisa menyetujui, menolak, memperkecil ukuran (faktor 0-1), atau mengetatkan stop.
Batas itu ditegakkan dua kali: skema tool di sini, lalu `_apply_review` di runner strategi.
"""

from dataclasses import dataclass, field

from taos.skills.runner import Review
from taos.tools.builtin.trading_context import DECIMAL_STRING, to_decimal
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "review"


@dataclass
class ReviewBox:
    """Tempat keputusan review satu kandidat. Keputusan pertama yang menang."""

    decisions: list[Review] = field(default_factory=list[Review])

    @property
    def decision(self) -> Review | None:
        return self.decisions[0] if self.decisions else None


def register_review_tool(registry: ToolRegistry, box: ReviewBox) -> None:
    def review_candidate(
        action: str, reason: str, factor: str = "1", tighter_stop: str | None = None
    ) -> dict[str, object]:
        if box.decisions:
            raise ValueError("this candidate was already reviewed")
        scale = to_decimal(factor, "factor")
        if scale > 1:
            raise ValueError("factor must be between 0 and 1 (you can only make the trade smaller)")
        stop = to_decimal(tighter_stop, "tighter_stop") if tighter_stop else None
        verdict = "approve" if action == "approve" else "reject"
        box.decisions.append(Review(verdict, scale, stop, reason[:500]))
        return {"recorded": verdict, "factor": str(scale), "tighter_stop": tighter_stop}

    registry.register(
        ToolEntry(
            name="review_candidate",
            toolset=TOOLSET,
            description=(
                "Decide on the strategy's trade candidate: approve or reject. You may shrink the "
                "size with factor (0-1] and tighten the stop with tighter_stop (above the "
                "computed stop, below entry). You cannot enlarge size or loosen the stop."
            ),
            schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["approve", "reject"]},
                    "reason": {"type": "string", "minLength": 1, "maxLength": 500},
                    "factor": dict(DECIMAL_STRING),
                    "tighter_stop": dict(DECIMAL_STRING),
                },
                "required": ["action", "reason"],
                "additionalProperties": False,
            },
            handler=review_candidate,
        )
    )
