"""Toolset `research` (#24, docs/06): skema tool dibangkitkan dari deskriptor saluran (R2).

Semua hasil ditandai untrusted (NFR-10) dan hanya masuk sebagai hasil tool, tidak pernah ke prompt
sistem. Hanya baca: tidak ada tool yang memposting, login, atau menyentuh kredensial (R18).
"""

from taos.research.channel import catalog, tool_schema
from taos.research.dispatch import ResearchService
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "research"
RESULT_BYTES = 64 * 1024


def register_research_tools(registry: ToolRegistry, service: ResearchService) -> None:
    registry.register(
        ToolEntry(
            name="research_catalog",
            toolset=TOOLSET,
            description="List research channels, their tools, parameters, and honest limits.",
            schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=lambda: {"channels": catalog(service.channels)},
            max_result_bytes=RESULT_BYTES,
        )
    )
    registry.register(
        ToolEntry(
            name="read_url",
            toolset=TOOLSET,
            description="Read a public link with the channel that owns it (GitHub, YouTube, web).",
            schema={
                "type": "object",
                "properties": {"url": {"type": "string", "minLength": 1, "maxLength": 2000}},
                "required": ["url"],
                "additionalProperties": False,
            },
            handler=_url_reader(service),
            timeout_s=75,
            max_result_bytes=RESULT_BYTES,
            untrusted_output=True,
        )
    )
    for channel in service.channels:
        for action in channel.actions:
            registry.register(
                ToolEntry(
                    name=f"{channel.name}_{action.name}",
                    toolset=TOOLSET,
                    description=f"[{channel.name}] {action.help}",
                    schema=tool_schema(action),
                    handler=_handler(service, channel.name, action.name),
                    timeout_s=action.timeout_s + 5,
                    max_result_bytes=RESULT_BYTES,
                    untrusted_output=True,
                )
            )


def _handler(service: ResearchService, channel: str, action: str):
    def run(**kwargs: object) -> dict[str, object]:
        return service.run(channel, action, kwargs).to_dict()

    return run


def _url_reader(service: ResearchService):
    def read_url(url: str) -> dict[str, object]:
        channel = service.route(url)
        key = "url" if channel.name == "web" else "target"
        return service.run(channel.name, "read", {key: url}).to_dict()

    return read_url
