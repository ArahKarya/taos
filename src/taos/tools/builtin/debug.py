"""Toolset `debug`: tool dummy F1 untuk menguji loop, tanpa uang, jaringan, atau config."""

from collections.abc import Callable
from datetime import UTC, datetime

from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "debug"


def register_debug_tools(
    registry: ToolRegistry, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> None:
    def echo(text: str) -> dict[str, str]:
        return {"text": text}

    def utc_now() -> dict[str, str]:
        return {"utc": clock().isoformat()}

    registry.register(
        ToolEntry(
            name="echo",
            toolset=TOOLSET,
            description="Return the given text unchanged. Use it to test tool calling.",
            schema={
                "type": "object",
                "properties": {"text": {"type": "string", "maxLength": 2000}},
                "required": ["text"],
                "additionalProperties": False,
            },
            handler=echo,
        )
    )
    registry.register(
        ToolEntry(
            name="utc_now",
            toolset=TOOLSET,
            description="Return the current UTC time in ISO-8601.",
            schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=utc_now,
        )
    )
