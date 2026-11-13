"""Saluran riset sebagai deskriptor deklaratif (docs/06 R1-R3).

Satu deskriptor menghasilkan katalog, skema tool LLM, validasi argumen, dan health check, sehingga
katalog dan skema tool tidak pernah menyimpang. Semua aksi hanya-baca (R18).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, cast

from taos.research.errors import ResearchError
from taos.research.urls import host_matches

if TYPE_CHECKING:
    from taos.research.dispatch import Call
    from taos.research.envelope import Item

ParamType = Literal["text", "integer", "array"]
Tier = Literal["builtin", "optional"]
Backend = Callable[[Mapping[str, object], "Call"], "list[Item]"]


@dataclass(frozen=True)
class Param:
    name: str
    help: str
    required: bool = False
    type: ParamType = "text"
    default: object = None
    minimum: int | None = None
    maximum: int | None = None
    # Hanya untuk `array`: JSON Schema lengkap; isinya divalidasi ketat oleh backend (B65 steps).
    schema: Mapping[str, object] | None = None


@dataclass(frozen=True)
class Action:
    name: str
    help: str
    params: tuple[Param, ...]
    backends: tuple[tuple[str, Backend], ...]
    timeout_s: float = 30.0
    probe: Mapping[str, object] | None = None  # contoh input untuk cek langsung (R15)


@dataclass(frozen=True)
class Channel:
    name: str
    description: str
    tier: Tier
    actions: tuple[Action, ...]
    domains: tuple[str, ...] = ()
    requires_secrets: frozenset[str] = frozenset()
    optional_secrets: frozenset[str] = frozenset()
    requires_module: str | None = None
    cache_ttl_s: int = 600
    limits: str = ""  # pernyataan kemampuan yang jujur (R20)
    extra: Mapping[str, object] = field(default_factory=dict[str, object])

    def action(self, name: str) -> Action:
        for action in self.actions:
            if action.name == name:
                return action
        valid = ", ".join(a.name for a in self.actions)
        raise ResearchError("invalid_input", f"unknown action {name!r}; valid: {valid}")

    def owns(self, url: str) -> bool:
        return bool(self.domains) and host_matches(url, self.domains)


def tool_schema(action: Action) -> dict[str, object]:
    properties: dict[str, object] = {}
    for param in action.params:
        spec: dict[str, object] = {"description": param.help}
        if param.type == "array":
            spec.update(param.schema or {"type": "array"})
        elif param.type == "integer":
            spec["type"] = "integer"
            if param.minimum is not None:
                spec["minimum"] = param.minimum
            if param.maximum is not None:
                spec["maximum"] = param.maximum
        else:
            spec["type"] = "string"
            spec["minLength"] = 1
            spec["maxLength"] = 2000
        properties[param.name] = spec
    return {
        "type": "object",
        "properties": properties,
        "required": [p.name for p in action.params if p.required],
        "additionalProperties": False,
    }


def validate_args(action: Action, raw: Mapping[str, object]) -> dict[str, object]:
    """Validasi ketat sebelum jaringan disentuh (R3): yang tidak dikenal ditolak."""
    known = {p.name for p in action.params}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ResearchError("invalid_input", f"unknown parameter(s): {', '.join(unknown)}")
    values: dict[str, object] = {}
    for param in action.params:
        value = _coerce(param, raw.get(param.name))
        if value is None:
            if param.required:
                raise ResearchError("invalid_input", f"missing required parameter {param.name}")
            value = param.default
        values[param.name] = value
    return values


def _coerce(param: Param, value: object) -> object:
    if value is None:
        return None
    if param.type == "text":
        if not isinstance(value, str):
            raise ResearchError("invalid_input", f"{param.name} must be text")
        return value.strip() or None
    if param.type == "array":
        if not isinstance(value, (list, tuple)):
            raise ResearchError("invalid_input", f"{param.name} must be a list")
        return tuple(cast("list[object] | tuple[object, ...]", value))
    number = _integer(param.name, value)
    low = param.minimum if param.minimum is not None else 1
    if number < low or (param.maximum is not None and number > param.maximum):
        bound = f"between {low} and {param.maximum}" if param.maximum else f">= {low}"
        raise ResearchError("invalid_input", f"{param.name} must be {bound}")
    return number


def _integer(name: str, value: object) -> int:
    if isinstance(value, bool):
        raise ResearchError("invalid_input", f"{name} must be an integer, not a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise ResearchError("invalid_input", f"{name} must be a whole number")


def catalog(channels: tuple[Channel, ...]) -> list[dict[str, object]]:
    """Katalog untuk model: per saluran dan aksi, parameter lengkap dan label backend (R2)."""
    return [
        {
            "channel": ch.name,
            "description": ch.description,
            "tier": ch.tier,
            "limits": ch.limits,
            "actions": [
                {
                    "tool": f"{ch.name}_{a.name}",
                    "help": a.help,
                    "params": [
                        {"name": p.name, "type": p.type, "required": p.required, "help": p.help}
                        for p in a.params
                    ],
                    "backends": [label for label, _ in a.backends],
                }
                for a in ch.actions
            ],
        }
        for ch in channels
    ]
