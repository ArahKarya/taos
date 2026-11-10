"""Toolset `delegate` (F5-5): parent meminta analisis ke child spesialis (FR-SUB-01)."""

from taos.agents.delegate import Delegator
from taos.agents.roles import ROLES
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "delegate"
CHILD_TIMEOUT_S = 300.0


def register_delegate_tools(registry: ToolRegistry, delegator: Delegator) -> None:
    registry.register(
        ToolEntry(
            name="delegate",
            toolset=TOOLSET,
            description=(
                "Ask a specialist analyst sub-agent for a structured brief (bias, score, "
                "confidence, summary, red flags). Research roles only see the goal, not the "
                "context. Analysts cannot trade."
            ),
            schema={
                "type": "object",
                "properties": {
                    "role": {"type": "string", "enum": sorted(ROLES)},
                    "goal": {"type": "string", "minLength": 3, "maxLength": 200},
                    "context": {"type": "string", "maxLength": 2000},
                },
                "required": ["role", "goal"],
                "additionalProperties": False,
            },
            handler=delegator.delegate,
            timeout_s=CHILD_TIMEOUT_S,
            untrusted_output=True,  # child membaca sumber luar
        )
    )
