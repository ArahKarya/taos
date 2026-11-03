"""Registry tool (FR-TOOL-01..03, FR-TOOL-07) dan `ToolView` yang beku per sesi."""

import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from taos.llm.types import ToolSpec

Handler = Callable[..., object]
AvailabilityCheck = Callable[[], bool]

AVAILABILITY_TTL_S = 30.0
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_MAX_RESULT_BYTES = 16 * 1024
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
# FR-TOOL-07: tidak ada tool yang mengubah config, batas risiko, kill switch, kunci, atau allowlist.
_FORBIDDEN_PREFIXES = ("config", "risk_limit", "kill_switch", "secret", "allowlist")


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class ToolEntry:
    name: str
    toolset: str
    description: str
    schema: Mapping[str, object]
    handler: Handler
    availability_check: AvailabilityCheck | None = None
    requires_secrets: frozenset[str] = frozenset()
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_result_bytes: int = DEFAULT_MAX_RESULT_BYTES
    untrusted_output: bool = False
    validator: Draft202012Validator = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", MappingProxyType(dict(self.schema)))
        object.__setattr__(self, "validator", Draft202012Validator(dict(self.schema)))

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=self.schema)

    def declared_arguments(self) -> frozenset[str]:
        properties = self.schema.get("properties", {})
        if not isinstance(properties, Mapping):
            return frozenset()
        return frozenset(cast("Mapping[str, object]", properties))


def _check_entry(entry: ToolEntry) -> None:
    for label, value in (("name", entry.name), ("toolset name", entry.toolset)):
        if not _NAME.fullmatch(value):
            raise RegistryError(f"invalid tool {label} {value!r}: use [a-z][a-z0-9_]{{0,63}}")
        if value.startswith(_FORBIDDEN_PREFIXES):
            raise RegistryError(
                f"tool {label} {value!r} is forbidden: tools must not change config, risk "
                "limits, kill switch, secrets, or allowlists"
            )
    try:
        Draft202012Validator.check_schema(dict(entry.schema))
    except SchemaError as exc:
        raise RegistryError(f"invalid schema for tool {entry.name!r}: {exc.message}") from None
    if entry.schema.get("type") != "object":
        raise RegistryError(f"schema for tool {entry.name!r} must have type 'object'")
    if entry.timeout_s <= 0:
        raise RegistryError(f"timeout for tool {entry.name!r} must be > 0")
    if entry.max_result_bytes < 256:
        raise RegistryError(f"max_result_bytes for tool {entry.name!r} must be >= 256")


class ToolRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, ToolEntry] = {}

    def register(self, entry: ToolEntry, *, override: bool = False) -> None:
        _check_entry(entry)
        if entry.name in self._entries and not override:
            raise RegistryError(f"tool {entry.name!r} is already registered")
        self._entries[entry.name] = entry

    def get(self, name: str) -> ToolEntry | None:
        return self._entries.get(name)

    def toolsets(self) -> frozenset[str]:
        return frozenset(entry.toolset for entry in self._entries.values())

    def view(
        self,
        toolsets: Iterable[str],
        *,
        available_secrets: Iterable[str] = (),
        clock: Callable[[], float] = time.monotonic,
    ) -> "ToolView":
        active = tuple(dict.fromkeys(toolsets))
        unknown = sorted(set(active) - self.toolsets())
        if unknown:
            raise RegistryError(f"unknown toolset(s): {unknown}")
        secrets = frozenset(available_secrets)
        candidates = [
            entry
            for entry in self._entries.values()
            if entry.toolset in active and entry.requires_secrets <= secrets
        ]
        return ToolView(active, candidates, clock)


class _AvailabilityCache:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, bool]] = {}

    def check(self, entry: ToolEntry) -> bool:
        if entry.availability_check is None:
            return True
        now = self._clock()
        with self._lock:
            cached = self._cache.get(entry.name)
            if cached is not None and now - cached[0] < AVAILABILITY_TTL_S:
                return cached[1]
        try:
            available = bool(entry.availability_check())
        except Exception:
            available = False
        with self._lock:
            self._cache[entry.name] = (now, available)
        return available


class ToolView:
    """Tool yang terlihat oleh model dalam satu sesi. Daftar specs tidak berubah setelah dibuat."""

    def __init__(
        self, toolsets: tuple[str, ...], candidates: list[ToolEntry], clock: Callable[[], float]
    ) -> None:
        self.toolsets = toolsets
        self._availability = _AvailabilityCache(clock)
        visible = [entry for entry in candidates if self._availability.check(entry)]
        self._entries: Mapping[str, ToolEntry] = MappingProxyType({e.name: e for e in visible})
        self._specs = tuple(entry.spec() for entry in visible)

    def specs(self) -> tuple[ToolSpec, ...]:
        return self._specs

    def get(self, name: str) -> ToolEntry | None:
        return self._entries.get(name)

    def is_available(self, name: str) -> bool:
        entry = self._entries.get(name)
        return entry is not None and self._availability.check(entry)
