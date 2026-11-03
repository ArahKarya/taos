from collections.abc import Callable

import pytest

from taos.tools.registry import RegistryError, ToolEntry, ToolRegistry

OBJECT = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}


def _entry(name: str = "echo", toolset: str = "debug", **kwargs: object) -> ToolEntry:
    values: dict[str, object] = {
        "name": name,
        "toolset": toolset,
        "description": "test tool",
        "schema": OBJECT,
        "handler": lambda text: {"text": text},
    }
    values.update(kwargs)
    return ToolEntry(**values)  # type: ignore[arg-type]


def test_register_and_get() -> None:
    registry = ToolRegistry()
    entry = _entry()

    registry.register(entry)

    assert registry.get("echo") is entry
    assert registry.toolsets() == frozenset({"debug"})


def test_spec_exposes_schema_read_only() -> None:
    spec = _entry().spec()

    assert spec.name == "echo"
    assert dict(spec.parameters) == OBJECT


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "array"},
        {"type": "object", "properties": {"x": {"type": "nonsense"}}},
        {"type": "object", "required": "x"},
        {},
    ],
)
def test_invalid_schema_is_rejected(schema: dict[str, object]) -> None:
    with pytest.raises(RegistryError, match="schema"):
        ToolRegistry().register(_entry(schema=schema))


@pytest.mark.parametrize("name", ["Echo", "1echo", "echo-tool", "", "e" * 65, "echo.x"])
def test_invalid_names_are_rejected(name: str) -> None:
    with pytest.raises(RegistryError, match="name"):
        ToolRegistry().register(_entry(name=name))


def test_name_collision_is_rejected_unless_override() -> None:
    registry = ToolRegistry()
    registry.register(_entry())
    replacement = _entry(description="v2")

    with pytest.raises(RegistryError, match="already registered"):
        registry.register(replacement)
    registry.register(replacement, override=True)

    assert registry.get("echo") is replacement


@pytest.mark.parametrize(
    ("name", "toolset"),
    [
        ("config_set", "debug"),
        ("set_value", "config"),
        ("risk_limit_raise", "debug"),
        ("kill_switch_off", "debug"),
        ("secret_read", "debug"),
        ("allowlist_add", "debug"),
        ("x", "secrets"),
    ],
)
def test_forbidden_tools_cannot_be_registered(name: str, toolset: str) -> None:
    with pytest.raises(RegistryError, match="forbidden"):
        ToolRegistry().register(_entry(name=name, toolset=toolset))


@pytest.mark.parametrize("timeout", [0, -1])
def test_timeout_must_be_positive(timeout: float) -> None:
    with pytest.raises(RegistryError, match="timeout"):
        ToolRegistry().register(_entry(timeout_s=timeout))


def test_view_only_contains_active_toolsets() -> None:
    registry = ToolRegistry()
    registry.register(_entry("echo", "debug"))
    registry.register(_entry("price", "market"))

    view = registry.view(["debug"])

    assert [s.name for s in view.specs()] == ["echo"]
    assert view.get("echo") is not None
    assert view.get("price") is None
    assert view.toolsets == ("debug",)


def test_view_excludes_tools_missing_secrets() -> None:
    registry = ToolRegistry()
    registry.register(_entry("echo", "debug"))
    registry.register(_entry("news", "debug", requires_secrets=frozenset({"NEWS_KEY"})))

    assert [s.name for s in registry.view(["debug"]).specs()] == ["echo"]
    names = [s.name for s in registry.view(["debug"], available_secrets={"NEWS_KEY"}).specs()]
    assert names == ["echo", "news"]


def test_view_excludes_tools_unavailable_at_start() -> None:
    registry = ToolRegistry()
    registry.register(_entry("echo", "debug"))
    registry.register(_entry("down", "debug", availability_check=lambda: False))

    assert [s.name for s in registry.view(["debug"]).specs()] == ["echo"]


def test_view_is_frozen_after_creation() -> None:
    registry = ToolRegistry()
    registry.register(_entry("echo", "debug"))
    view = registry.view(["debug"])

    registry.register(_entry("later", "debug"))

    assert [s.name for s in view.specs()] == ["echo"]


def test_unknown_toolset_is_rejected() -> None:
    with pytest.raises(RegistryError, match="unknown toolset"):
        ToolRegistry().view(["nope"])


def test_availability_is_cached_for_30_seconds() -> None:
    calls: list[int] = []
    now = [100.0]

    def check() -> bool:
        calls.append(1)
        return True

    registry = ToolRegistry()
    registry.register(_entry("echo", "debug", availability_check=check))
    clock: Callable[[], float] = lambda: now[0]  # noqa: E731
    view = registry.view(["debug"], clock=clock)
    calls.clear()

    assert view.is_available("echo")
    now[0] += 29
    assert view.is_available("echo")
    now[0] += 2
    assert view.is_available("echo")

    assert len(calls) == 1  # hasil saat view dibuat ikut ter-cache


def test_failing_availability_check_means_unavailable() -> None:
    def broken() -> bool:
        raise RuntimeError("boom")

    registry = ToolRegistry()
    registry.register(_entry("echo", "debug"))
    registry.register(_entry("flaky", "debug", availability_check=broken))

    assert [s.name for s in registry.view(["debug"]).specs()] == ["echo"]
